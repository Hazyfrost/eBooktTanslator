package com.ebooktranslator.offline;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.net.wifi.WifiManager;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/**
 * Keeps the translation worker alive when the WebView goes to the background,
 * and mirrors its progress into an ongoing notification.
 */
public class TranslationService extends Service {
    private static final String TAG = "EbookTranslateService";
    private static final String CHANNEL = "translation_progress";
    private static final int ONGOING_ID = 4101;
    private static final int FINAL_ID = 4102;
    public static final String ACTION_START = "com.ebooktranslator.offline.START_TRANSLATION";
    public static final String ACTION_STOP = "com.ebooktranslator.offline.STOP_TRANSLATION";
    public static final String EXTRA_BOOK = "book_id";
    public static final String EXTRA_SERVER = "server_url";

    private volatile boolean running = false;
    private String currentBook = "";
    private Thread worker;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private NotificationManager manager;
    private SharedPreferences prefs;

    @Override public void onCreate() {
        super.onCreate();
        manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        prefs = getSharedPreferences("translation_service", MODE_PRIVATE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL, "翻译进度", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("后台翻译进度");
            channel.setShowBadge(false);
            manager.createNotificationChannel(channel);
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) {
            String taskBook = prefs.getString("book_id", "");
            String taskServer = prefs.getString("server_url", "");
            if (taskBook == null || taskBook.isEmpty()
                    || taskServer == null || taskServer.isEmpty()) {
                stopSelf();
                return START_NOT_STICKY;
            }
            startForeground(ONGOING_ID,
                    buildNotification("正在恢复后台翻译…", 0, 0, true, true));
            acquireWakeLock();
            recoverEngineAndResume(taskBook, taskServer);
            return START_STICKY;
        }
        if (ACTION_STOP.equals(intent.getAction())) {
            prefs.edit().clear().apply();
            stopSelf();
            return START_NOT_STICKY;
        }
        String bookId = intent.getStringExtra(EXTRA_BOOK);
        String server = intent.getStringExtra(EXTRA_SERVER);
        if (bookId == null || bookId.isEmpty() || server == null) {
            // START_STICKY restart after a process kill: recover the task.
            bookId = prefs.getString("book_id", "");
            server = prefs.getString("server_url", "");
        } else {
            prefs.edit().putString("book_id", bookId)
                    .putString("server_url", server).apply();
        }
        if (bookId == null || bookId.isEmpty() || server == null || server.isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        acquireWakeLock();
        final String taskBook = bookId;
        final String taskServer = server;
        boolean restart = worker == null || !worker.isAlive()
                || !taskBook.equals(currentBook);
        if (restart) {
            startForeground(ONGOING_ID,
                    buildNotification("正在启动翻译…", 0, 0, true, true));
            running = false;
            if (worker != null) worker.interrupt();
            currentBook = taskBook;
            running = true;
            worker = new Thread(() -> poll(taskBook, taskServer), "translation-notifier");
            worker.start();
        }
        return START_STICKY;
    }

    private void recoverEngineAndResume(String bookId, String server) {
        new Thread(() -> {
            try {
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(this));
                }
                Python.getInstance().getModule("android_server")
                        .callAttr("start", getFilesDir().getAbsolutePath());
                postResume(server, bookId);
                currentBook = bookId;
                running = true;
                worker = new Thread(() -> poll(bookId, server), "translation-notifier");
                worker.start();
            } catch (Throwable e) {
                Log.e(TAG, "cannot recover translation engine", e);
                finishForState("interrupted");
            }
        }, "translation-recover").start();
    }

    private void postResume(String server, String bookId) {
        try {
            String base = server.endsWith("/") ? server : server + "/";
            String urlText = base + "api/books/"
                    + URLEncoder.encode(bookId, "UTF-8") + "/translate";
            HttpURLConnection conn = (HttpURLConnection)
                    new URL(urlText).openConnection();
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(20000);
            conn.setRequestProperty("Content-Type", "application/json");
            byte[] body = "{\"resume\":true}".getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(body.length);
            try (java.io.OutputStream out = conn.getOutputStream()) {
                out.write(body);
            }
            int code = conn.getResponseCode();
            conn.disconnect();
            if (code >= 400) Log.w(TAG, "resume HTTP " + code);
        } catch (Exception e) {
            Log.w(TAG, "resume request failed", e);
        }
    }

    private void poll(String bookId, String server) {
        long started = System.currentTimeMillis();
        boolean sawRunning = false;
        int lastPercent = -1;
        int failures = 0;
        long lastWakeCheck = started;
        while (running) {
            long now = System.currentTimeMillis();
            if (now - lastWakeCheck > 60000L) {
                acquireWakeLock();
                lastWakeCheck = now;
            }
            JSONObject task = null;
            try {
                task = getTask(server, bookId);
                failures = 0;
            } catch (Exception e) {
                failures++;
                Log.w(TAG, "task poll failed (" + failures + ")", e);
                // Keep foreground service alive during transient GIL/network stalls;
                // only surface a hint notification after 3 consecutive misses, and
                // never voluntarily tear down :engine while Python may still be working.
                if (failures == 3) {
                    manager.notify(ONGOING_ID,
                            buildNotification("引擎繁忙，正在保持后台翻译…", 0, 0, true, true));
                }
                if (failures >= 60) {
                    finishForState("interrupted");
                    return;
                }
            }
            if (task != null) {
                String state = task.optString("state", "");
                boolean isRunning = "running".equals(state) && task.optBoolean("running", true);
                if (isRunning) {
                    failures = 0;
                    sawRunning = true;
                    int done = task.optInt("done", 0);
                    int total = task.optInt("total", 0);
                    int pct = total > 0
                            ? Math.max(0, Math.min(100, Math.round(done * 100f / total))) : 0;
                    String text = total > 0
                            ? "已完成 " + done + " / " + total + " 段"
                            : "正在翻译…";
                    String message = task.optString("message", "");
                    if (!message.isEmpty()) text += " · " + message;
                    if (pct != lastPercent || failures > 0) {
                        lastPercent = pct;
                        manager.notify(ONGOING_ID,
                                buildNotification(text, done, total, total <= 0, true));
                    }
                } else if (sawRunning || System.currentTimeMillis() - started > 30000) {
                    finishForState(state);
                    return;
                }
            }
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                Thread.sleep(pm != null && !pm.isInteractive() ? 4500 : 1500);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    private JSONObject getTask(String server, String bookId) throws Exception {
        String base = server.endsWith("/") ? server : server + "/";
        URL url = new URL(base + "api/books/"
                + URLEncoder.encode(bookId, "UTF-8") + "/task");
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setConnectTimeout(5000);
        conn.setReadTimeout(15000);
        try (InputStream input = conn.getInputStream()) {
            byte[] buffer = new byte[8192];
            int read;
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            while ((read = input.read(buffer)) >= 0) {
                if (read > 0) out.write(buffer, 0, read);
            }
            return new JSONObject(out.toString("UTF-8"));
        } finally {
            conn.disconnect();
        }
    }

    private void finishForState(String state) {
        prefs.edit().clear().apply();
        currentBook = "";
        if (wifiLock != null && wifiLock.isHeld()) {
            wifiLock.release();
            wifiLock = null;
        }
        String text;
        if ("done".equals(state) || "done_with_errors".equals(state)) {
            text = "翻译已完成";
        } else if ("cancelled".equals(state)) {
            text = "翻译已暂停";
        } else if ("failed".equals(state)) {
            text = "翻译失败，打开应用查看详情";
        } else {
            text = "翻译已中断，打开应用继续";
        }
        Notification completed = buildNotification(text, 0, 0, false, false);
        completed.flags = Notification.FLAG_AUTO_CANCEL;
        stopForeground(true);
        manager.notify(FINAL_ID, completed);
        stopSelf();
    }

    private Notification buildNotification(String text, int done, int total,
                                           boolean indeterminate, boolean ongoing) {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL)
                : new Notification.Builder(this);
        builder.setSmallIcon(R.drawable.ic_stat_translate)
                .setContentTitle("电子书翻译台")
                .setContentText(text)
                .setContentIntent(pi)
                .setOnlyAlertOnce(true)
                .setOngoing(ongoing)
                .setCategory(Notification.CATEGORY_PROGRESS);
        if (total > 0) {
            builder.setProgress(total, done, indeterminate);
        } else {
            builder.setProgress(0, 0, indeterminate);
        }
        return builder.build();
    }

    private void acquireWakeLock() {
        if (wakeLock == null || !wakeLock.isHeld()) {
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                        "EbookTranslator:translation");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire(6 * 60 * 60 * 1000L);
            } catch (Exception e) {
                Log.w(TAG, "wake lock failed", e);
            }
        }
        if (wifiLock == null || !wifiLock.isHeld()) {
            try {
                WifiManager wm = (WifiManager) getApplicationContext()
                        .getSystemService(Context.WIFI_SERVICE);
                if (wm != null) {
                    int mode = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                            ? WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                            : WifiManager.WIFI_MODE_FULL_HIGH_PERF;
                    wifiLock = wm.createWifiLock(mode, "EbookTranslator:wifi");
                    wifiLock.setReferenceCounted(false);
                    wifiLock.acquire();
                }
            } catch (Exception e) {
                Log.w(TAG, "wifi lock failed", e);
            }
        }
    }

    @Override public void onTimeout(int startId, int fgsType) {
        Log.w(TAG, "Foreground service timeout reached, stopping cleanly");
        running = false;
        finishForState("interrupted");
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}

package com.ebooktranslator.offline;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/** Foreground watcher for AI review and template-learning queue jobs. */
public class TaskWatchService extends Service {
    private static final String TAG = "EbookTaskWatch";
    private static final String CHANNEL = "task_progress";
    private static final int ONGOING_ID = 4201;
    private static final int FINAL_ID = 4202;
    public static final String ACTION_START = "com.ebooktranslator.offline.WATCH_TASK";
    public static final String ACTION_STOP = "com.ebooktranslator.offline.STOP_WATCH";
    public static final String EXTRA_KIND = "kind";
    public static final String EXTRA_BOOK = "book_id";
    public static final String EXTRA_SERVER = "server_url";
    public static final String KIND_AI = "ai_review";
    public static final String KIND_TEMPLATE = "template_learn";

    private volatile boolean running = false;
    private String currentKind = "";
    private String currentBook = "";
    private Thread worker;
    private PowerManager.WakeLock wakeLock;
    private NotificationManager manager;

    @Override public void onCreate() {
        super.onCreate();
        manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL, "任务通知", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("AI 审阅与模板学习进度");
            channel.setShowBadge(false);
            manager.createNotificationChannel(channel);
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) return START_NOT_STICKY;
        if (ACTION_STOP.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        String kind = intent.getStringExtra(EXTRA_KIND);
        String book = intent.getStringExtra(EXTRA_BOOK);
        String server = intent.getStringExtra(EXTRA_SERVER);
        if (kind == null || server == null) {
            stopSelf();
            return START_NOT_STICKY;
        }
        // When translation has just finished, its completion notification stays
        // in the shade; replace it with the new task's progress notification.
        manager.cancel(4102);
        manager.cancel(4101);
        acquireWakeLock();
        final String taskKind = kind;
        final String taskBook = book == null ? "" : book;
        final String taskServer = server;
        boolean restart = worker == null || !worker.isAlive()
                || !taskKind.equals(currentKind) || !taskBook.equals(currentBook);
        if (restart) {
            startForeground(ONGOING_ID, notification(
                    KIND_AI.equals(kind) ? "正在准备 AI 审阅…" : "正在准备模板学习…",
                    0, 0, true, true));
            running = false;
            if (worker != null) worker.interrupt();
            currentKind = taskKind;
            currentBook = taskBook;
            running = true;
            worker = new Thread(() -> poll(taskKind, taskBook, taskServer), "task-watch");
            worker.start();
        }
        return START_NOT_STICKY;
    }

    private void poll(String kind, String bookId, String server) {
        long started = System.currentTimeMillis();
        boolean sawBusy = false;
        int failures = 0;
        int lastPct = -1;
        while (running) {
            try {
                JSONObject data;
                if (KIND_AI.equals(kind)) {
                    data = getJson(server, "api/books/"
                            + URLEncoder.encode(bookId, "UTF-8") + "/ai-review");
                } else {
                    data = getJson(server, "api/template-studio/queue");
                }
                failures = 0;
                boolean busy;
                int done = 0, total = 0;
                String text;
                if (KIND_AI.equals(kind)) {
                    String state = data.optString("state", "");
                    busy = "running".equals(state) && data.optBoolean("running", true);
                    done = data.optInt("done", 0);
                    total = data.optInt("total", 0);
                    text = total > 0 ? "AI 审阅 · " + done + "/" + total + " 批" : "AI 审阅中…";
                } else {
                    JSONArray items = data.optJSONArray("items");
                    int active = 0, finished = 0, failed = 0;
                    if (items != null) {
                        for (int i = 0; i < items.length(); i++) {
                            JSONObject job = items.optJSONObject(i);
                            if (job == null) continue;
                            String status = job.optString("status", "");
                            if ("running".equals(status) || "queued".equals(status)) active++;
                            if ("done".equals(status)) finished++;
                            if ("failed".equals(status)) failed++;
                        }
                    }
                    busy = active > 0;
                    done = finished;
                    total = finished + active + failed;
                    text = active > 0
                            ? "模板学习 · 进行中，已完成 " + finished + " 项"
                            : "模板学习 · 已完成 " + finished + " 项";
                }
                if (busy) {
                    sawBusy = true;
                    int pct = total > 0 ? Math.max(0, Math.min(100,
                            Math.round(done * 100f / total))) : 0;
                    if (pct != lastPct) {
                        lastPct = pct;
                        manager.notify(ONGOING_ID,
                                notification(text, done, total, total <= 0, true));
                    }
                } else if (sawBusy || System.currentTimeMillis() - started > 20000) {
                    finish(kind, data);
                    return;
                }
            } catch (Exception e) {
                failures++;
                Log.w(TAG, "watch failed", e);
                if (failures >= 5) {
                    finish(kind, null);
                    return;
                }
            }
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                Thread.sleep(pm != null && !pm.isInteractive() ? 6000 : 2000);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    private void finish(String kind, JSONObject data) {
        currentKind = "";
        currentBook = "";
        String title;
        if (KIND_AI.equals(kind)) {
            String state = data == null ? "" : data.optString("state", "");
            if ("done".equals(state)) title = "AI 通篇审阅已完成";
            else if ("failed".equals(state)) title = "AI 通篇审阅失败";
            else if (data == null) title = "AI 通篇审阅已中断";
            else title = "AI 通篇审阅已中断，打开应用继续";
        } else {
            if (data == null) title = "模板学习已中断";
            else {
                JSONArray items = data.optJSONArray("items");
                int failed = 0;
                if (items != null) {
                    for (int i = 0; i < items.length(); i++) {
                        JSONObject job = items.optJSONObject(i);
                        if (job != null && "failed".equals(job.optString("status", ""))) {
                            failed++;
                        }
                    }
                }
                title = failed > 0 ? "模板学习完成，部分任务失败"
                        : "模板学习已完成";
            }
        }
        Notification done = notification(title, 0, 0, false, false);
        done.flags = Notification.FLAG_AUTO_CANCEL;
        stopForeground(true);
        manager.notify(FINAL_ID, done);
        stopSelf();
    }

    private JSONObject getJson(String server, String path) throws Exception {
        String base = server.endsWith("/") ? server : server + "/";
        HttpURLConnection conn = (HttpURLConnection) new URL(base + path).openConnection();
        conn.setConnectTimeout(6000);
        conn.setReadTimeout(10000);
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

    private Notification notification(String text, int done, int total,
                                      boolean indeterminate, boolean ongoing) {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL)
                : new Notification.Builder(this);
        b.setSmallIcon(R.drawable.ic_stat_translate)
                .setContentTitle("电子书翻译台")
                .setContentText(text)
                .setContentIntent(pi)
                .setOnlyAlertOnce(true)
                .setOngoing(ongoing)
                .setCategory(Notification.CATEGORY_PROGRESS);
        if (total > 0) b.setProgress(total, done, indeterminate);
        else b.setProgress(0, 0, indeterminate);
        return b.build();
    }

    private void acquireWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) return;
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                    "EbookTranslator:task-watch");
            wakeLock.setReferenceCounted(false);
            wakeLock.acquire(2 * 60 * 60 * 1000L);
        } catch (Exception e) {
            Log.w(TAG, "wake lock failed", e);
        }
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}

package com.ebooktranslator.offline;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.Manifest;
import android.app.DownloadManager;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Parcelable;
import android.provider.OpenableColumns;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.OvershootInterpolator;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

public class MainActivity extends Activity {
    private static final String TAG = "EbookOffline";
    private static final int FILE_CHOOSER = 4201;
    private WebView webView;
    private TextView loading;
    private ImageView splashIcon;
    private FrameLayout splashRoot;
    private ValueCallback<Uri[]> fileCallback;
    private boolean pageReady = false;
    private AlertDialog exitDialog;
    private int insetTop = 0;
    private int insetBottom = 0;
    private String serverUrl = "";
    private int webLoadRetries = 0;
    private volatile boolean engineStarting = false;
    private File pendingImportFile;
    private File pendingPdfOcrFile;
    private AlertDialog incomingChoiceDialog;
    private boolean importing = false;
    private static final Set<String> EBOOK_EXTENSIONS = new HashSet<>(Arrays.asList(
            ".epub", ".pdf", ".mobi", ".azw3", ".docx",
            ".html", ".htm", ".xhtml", ".txt", ".text",
            ".md", ".markdown", ".mdown"));

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // Edge-to-edge: the WebView draws under status/navigation bars, while
        // CSS safe-area variables keep interactive content out from under them.
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        getWindow().setStatusBarColor(Color.TRANSPARENT);
        getWindow().setNavigationBarColor(Color.TRANSPARENT);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            getWindow().setNavigationBarContrastEnforced(false);
        }
        WindowInsetsControllerCompat controller =
                WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        controller.setAppearanceLightStatusBars(true);
        controller.setAppearanceLightNavigationBars(true);
        showLoading();
        handleIncomingIntent(getIntent());
        startEngineAndLoad();
    }

    private void startEngineAndLoad() {
        if (engineStarting) return;
        engineStarting = true;
        try {
            startService(new Intent(this, EngineService.class));
        } catch (Exception e) {
            Log.w(TAG, "cannot prestart EngineService", e);
        }
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    String url = waitForEngineServer("127.0.0.1", 18765, 45000);
                    runOnUiThread(new Runnable() {
                        @Override public void run() { showWeb(url); }
                    });
                } catch (Throwable e) {
                    Log.e(TAG, "offline server failed", e);
                    runOnUiThread(new Runnable() {
                        @Override public void run() { showError(e); }
                    });
                } finally {
                    engineStarting = false;
                }
            }
        }, "offline-start").start();
    }

    private String waitForEngineServer(String host, int port, long timeoutMs) throws Exception {
        long deadline = System.currentTimeMillis() + timeoutMs;
        long lastRestart = System.currentTimeMillis();
        while (System.currentTimeMillis() < deadline) {
            File errFile = EngineService.bootErrorFile(this);
            if (errFile != null && errFile.exists() && errFile.length() > 0) {
                String bootErr = readBootError(errFile);
                if (bootErr != null && !bootErr.trim().isEmpty()) {
                    throw new RuntimeException("本地引擎启动失败：\n" + bootErr);
                }
            }
            try (java.net.Socket s = new java.net.Socket()) {
                s.connect(new java.net.InetSocketAddress(host, port), 400);
                return "http://" + host + ":" + port + "/";
            } catch (Exception ignored) {
                if (System.currentTimeMillis() - lastRestart >= 5000) {
                    lastRestart = System.currentTimeMillis();
                    try {
                        startService(new Intent(this, EngineService.class));
                    } catch (Exception e) {
                        Log.w(TAG, "cannot restart EngineService", e);
                    }
                }
                Thread.sleep(150);
            }
        }
        File errFile = EngineService.bootErrorFile(this);
        if (errFile != null && errFile.exists() && errFile.length() > 0) {
            String bootErr = readBootError(errFile);
            if (bootErr != null && !bootErr.trim().isEmpty()) {
                throw new RuntimeException("本地引擎启动失败：\n" + bootErr);
            }
        }
        throw new RuntimeException("本地服务器启动超时：engine。");
    }

    private String readBootError(File errFile) {
        try (java.io.FileInputStream in = new java.io.FileInputStream(errFile)) {
            byte[] buf = new byte[2000];
            int n = in.read(buf);
            if (n <= 0) return "";
            return new String(buf, 0, n, "UTF-8");
        } catch (Exception e) {
            return "";
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIncomingIntent(intent);
        if (pageReady) {
            importPendingFile();
            openPendingPdfOcrFile();
        }
    }

    private void handleIncomingIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        if (!Intent.ACTION_SEND.equals(action)
                && !Intent.ACTION_SEND_MULTIPLE.equals(action)
                && !Intent.ACTION_VIEW.equals(action)) return;
        Uri uri = null;
        if (Intent.ACTION_VIEW.equals(action)) {
            uri = intent.getData();
        } else {
            Parcelable extra = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (extra instanceof Uri) uri = (Uri) extra;
            if (uri == null && intent.getClipData() != null
                    && intent.getClipData().getItemCount() > 0) {
                uri = intent.getClipData().getItemAt(0).getUri();
            }
        }
        if (uri == null) return;
        final Uri incoming = uri;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    File file = copyIncomingFile(incoming);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            promptIncomingFileAction(file);
                        }
                    });
                } catch (Throwable e) {
                    Log.e(TAG, "incoming ebook failed", e);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            Toast.makeText(MainActivity.this,
                                    "无法读取分享的电子书：" + e.getMessage(),
                                    Toast.LENGTH_LONG).show();
                        }
                    });
                }
            }
        }, "incoming-ebook").start();
    }

    private File copyIncomingFile(Uri uri) throws Exception {
        ContentResolver resolver = getContentResolver();
        String name = queryDisplayName(uri);
        if (name == null || name.trim().isEmpty()) name = uri.getLastPathSegment();
        if (name == null) name = "shared_ebook";
        name = URLDecoder.decode(name, "UTF-8");
        name = name.replace('\\', '_').replace('/', '_');
        name = name.replaceAll("[\\x00-\\x1f:*?\"<>|]", "_").trim();
        if (name.isEmpty()) name = "shared_ebook";
        String ext = "";
        int dot = name.lastIndexOf('.');
        if (dot >= 0) ext = name.substring(dot).toLowerCase(Locale.ROOT);
        if (!EBOOK_EXTENSIONS.contains(ext)) {
            ext = extensionForMime(resolver.getType(uri));
            if (!EBOOK_EXTENSIONS.contains(ext)) {
                throw new Exception("不支持该文件类型；请选择 EPUB、PDF、DOCX、TXT、MD、HTML、MOBI 或 AZW3");
            }
            if (dot >= 0) name = name.substring(0, dot) + ext;
            else name = name + ext;
        }
        File dir = new File(getCacheDir(), "incoming");
        if (!dir.exists() && !dir.mkdirs()) throw new Exception("无法创建导入目录");
        File dest = new File(dir, System.currentTimeMillis() + "_" + name);
        InputStream in = resolver.openInputStream(uri);
        if (in == null) throw new Exception("文件不可读");
        try (InputStream input = in; OutputStream output = new FileOutputStream(dest)) {
            byte[] buffer = new byte[64 * 1024];
            int read;
            while ((read = input.read(buffer)) >= 0) {
                if (read > 0) output.write(buffer, 0, read);
            }
        }
        return dest;
    }

    private String queryDisplayName(Uri uri) {
        Cursor cursor = null;
        try {
            cursor = getContentResolver().query(uri,
                    new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null);
            if (cursor != null && cursor.moveToFirst()) {
                int index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (index >= 0) return cursor.getString(index);
            }
        } catch (Exception ignored) {
        } finally {
            if (cursor != null) cursor.close();
        }
        return null;
    }

    private String extensionForMime(String mime) {
        if (mime == null) return "";
        mime = mime.toLowerCase(Locale.ROOT).split(";")[0].trim();
        switch (mime) {
            case "application/epub+zip": return ".epub";
            case "application/pdf": return ".pdf";
            case "application/x-mobipocket-ebook": return ".mobi";
            case "application/vnd.amazon.ebook": return ".azw3";
            case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
                return ".docx";
            case "text/plain": return ".txt";
            case "text/markdown": return ".md";
            case "text/html":
            case "application/xhtml+xml": return ".html";
            default: return "";
        }
    }

    private void importPendingFile() {
        if (!pageReady || importing || pendingImportFile == null
                || serverUrl.isEmpty()) return;
        final File file = pendingImportFile;
        pendingImportFile = null;
        importing = true;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    String bookId = postImport(file);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            importing = false;
                            Toast.makeText(MainActivity.this,
                                    "电子书导入完成", Toast.LENGTH_SHORT).show();
                            openImportedBook(bookId);
                        }
                    });
                    // The backend has copied the book into its own data directory.
                    //noinspection ResultOfMethodCallIgnored
                    file.delete();
                } catch (Throwable e) {
                    Log.e(TAG, "ebook import failed", e);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            importing = false;
                            Toast.makeText(MainActivity.this,
                                    "导入失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                        }
                    });
                }
            }
        }, "ebook-import").start();
    }

    private String postImport(File file) throws Exception {
        URL url = new URL(new URL(serverUrl), "api/import");
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setConnectTimeout(20000);
        conn.setReadTimeout(600000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        byte[] body = new JSONObject().put("path", file.getAbsolutePath())
                .toString().getBytes(StandardCharsets.UTF_8);
        conn.setFixedLengthStreamingMode(body.length);
        try (OutputStream out = conn.getOutputStream()) {
            out.write(body);
        }
        int code = conn.getResponseCode();
        InputStream stream = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        String text = readAll(stream);
        if (code != 200) {
            String message = text;
            try {
                message = new JSONObject(text).optString("detail", text);
            } catch (Exception ignored) {
            }
            throw new Exception(message);
        }
        return new JSONObject(text).getString("book_id");
    }

    private String readAll(InputStream stream) throws Exception {
        if (stream == null) return "";
        try (InputStream input = stream;
             java.io.ByteArrayOutputStream output = new java.io.ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            int read;
            while ((read = input.read(buffer)) >= 0) {
                if (read > 0) output.write(buffer, 0, read);
            }
            return output.toString("UTF-8");
        }
    }

    private void promptIncomingFileAction(final File file) {
        pendingIncomingChoiceFile = file;
        presentIncomingChoiceModal();
    }

    private File pendingIncomingChoiceFile;

    private void presentIncomingChoiceModal() {
        if (webView == null || !pageReady || pendingIncomingChoiceFile == null) return;
        final File file = pendingIncomingChoiceFile;
        pendingIncomingChoiceFile = null;
        String displayName = file.getName().replaceFirst("^\\d+_", "");
        boolean isPdf = displayName.toLowerCase(Locale.ROOT).endsWith(".pdf");
        String js = "(function(){if(window.ETShowIncomingFileModal)"
                + "ETShowIncomingFileModal(" + JSONObject.quote(file.getAbsolutePath()) + ","
                + JSONObject.quote(displayName) + "," + (isPdf ? "true" : "false") + ");})()";
        webView.evaluateJavascript(js, null);
    }

    private void openPendingPdfOcrFile() {
        if (webView == null || !pageReady || pendingPdfOcrFile == null) return;
        final File file = pendingPdfOcrFile;
        pendingPdfOcrFile = null;
        String cleanName = file.getName().replaceFirst("^\\d+_", "");
        int dot = cleanName.lastIndexOf('.');
        String title = dot > 0 ? cleanName.substring(0, dot) : cleanName;
        String js = "(function(){"
                + "if(typeof mobileGo==='function'&&document.body.classList.contains('mobile-app'))mobileGo('pdfocr');"
                + "else if(typeof showView==='function')showView('pdfocr');"
                + "var p=document.getElementById('ocrPdfPath');if(p)p.value=" + JSONObject.quote(file.getAbsolutePath()) + ";"
                + "var t=document.getElementById('ocrTitle');if(t)t.value=" + JSONObject.quote(title) + ";"
                + "if(typeof estimatePdfOcr==='function')estimatePdfOcr();"
                + "})()";
        webView.evaluateJavascript(js, null);
    }

    private void openImportedBook(String bookId) {
        if (webView == null || !pageReady || bookId == null || bookId.isEmpty()) return;
        String js = "(function(){if(typeof loadProjects!=='function'||typeof selectBook!=='function')return;"
                + "return loadProjects().then(function(){return selectBook(" + JSONObject.quote(bookId) + ");})"
                + ".then(function(){if(document.body.classList.contains('mobile-app')"
                + "&&typeof mobileGo==='function')mobileGo('prepare');});})()";
        webView.evaluateJavascript(js, null);
    }

    private void showLoading() {
        splashRoot = new FrameLayout(this);
        splashRoot.setBackgroundColor(Color.rgb(247, 247, 245));
        splashIcon = new ImageView(this);
        splashIcon.setImageResource(R.drawable.splash);
        splashIcon.setScaleType(ImageView.ScaleType.FIT_CENTER);
        int size = (int) (315 * getResources().getDisplayMetrics().density);
        GradientDrawable card = new GradientDrawable();
        card.setColor(Color.WHITE);
        card.setCornerRadius(45 * getResources().getDisplayMetrics().density);
        splashIcon.setBackground(card);
        splashIcon.setClipToOutline(true);
        splashIcon.setElevation(10 * getResources().getDisplayMetrics().density);
        FrameLayout.LayoutParams iconParams = new FrameLayout.LayoutParams(size, size);
        iconParams.gravity = Gravity.CENTER;
        splashRoot.addView(splashIcon, iconParams);
        splashIcon.setAlpha(0f);
        splashIcon.setScaleX(0.72f);
        splashIcon.setScaleY(0.72f);
        splashIcon.setTranslationY(22 * getResources().getDisplayMetrics().density);
        splashIcon.animate().alpha(1f).scaleX(1f).scaleY(1f).translationY(0f)
                .setDuration(520).setInterpolator(new OvershootInterpolator(1.2f)).start();
        // Kept for startup failures only; the normal splash shows just the icon.
        loading = new TextView(this);
        loading.setTextColor(Color.rgb(55, 78, 94));
        loading.setGravity(Gravity.CENTER);
        loading.setVisibility(View.GONE);
        splashRoot.addView(loading, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(splashRoot);
    }

    private void showError(Throwable e) {
        StringWriter sw = new StringWriter();
        e.printStackTrace(new PrintWriter(sw));
        String msg = sw.toString();
        if (msg.length() > 4000) msg = msg.substring(0, 4000);
        if (splashIcon != null) splashIcon.setVisibility(View.GONE);
        if (loading != null) {
            loading.setVisibility(View.VISIBLE);
            loading.setText("本地服务器启动失败：\n\n" + msg + "\n\n（点击屏幕重试启动）");
            loading.setTextSize(14);
            loading.setBackgroundColor(Color.rgb(247, 247, 245));
            loading.bringToFront();
            loading.setClickable(true);
            loading.setOnClickListener(v -> {
                loading.setVisibility(View.GONE);
                if (splashIcon != null) splashIcon.setVisibility(View.VISIBLE);
                startEngineAndLoad();
            });
        }
    }

    private void applyInsetsToPage() {
        if (webView == null || !pageReady) return;
        String js = "(function(){var r=document.documentElement;"
                + "r.style.setProperty('--safe-top','" + insetTop + "px');"
                + "r.style.setProperty('--safe-bottom','" + insetBottom + "px');"
                + "})();";
        webView.evaluateJavascript(js, null);
    }

    private void finishNativeSplash() {
        if (splashRoot == null || splashIcon == null || splashRoot.getAlpha() == 0f) return;
        // The WebView has its own splash. Hide that duplicate before the native
        // splash leaves, so the same image appears only once for the whole launch.
        webView.evaluateJavascript(
                "(function(){document.documentElement.classList.remove('booting');" +
                "var s=document.getElementById('splash');" +
                "if(s){s.style.display='none';s.classList.add('leaving');}})();", null);
        float density = getResources().getDisplayMetrics().density;
        splashRoot.postDelayed(() -> {
            if (splashRoot == null) return;
            splashRoot.animate().alpha(0f).translationY(90 * density)
                    .setDuration(220)
                    .withEndAction(() -> {
                        if (splashRoot == null) return;
                        if (splashRoot.getParent() instanceof ViewGroup) {
                            ((ViewGroup) splashRoot.getParent()).removeView(splashRoot);
                        }
                        splashRoot = null;
                        splashIcon = null;
                    }).start();
        }, 220);
    }

    private void showWeb(String url) {
        serverUrl = url;
        webView = new WebView(this);
        webView.clearCache(true);
        webView.setBackgroundColor(Color.WHITE);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setAllowFileAccess(true);
        ws.setAllowContentAccess(true);
        ws.setLoadWithOverviewMode(true);
        ws.setUseWideViewPort(true);
        ws.setBuiltInZoomControls(false);
        ws.setDisplayZoomControls(false);
        ws.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);

        webView.setWebViewClient(new WebViewClient() {
            @Override public void onPageFinished(WebView view, String url) {
                webLoadRetries = 0;
                if (url != null && (url.startsWith("http://127.0.0.1:") || url.startsWith("http://localhost:"))) {
                    pageReady = true;
                    applyInsetsToPage();
                    finishNativeSplash();
                    presentIncomingChoiceModal();
                    importPendingFile();
                    openPendingPdfOcrFile();
                }
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request == null || !request.isForMainFrame()) return;
                if (webLoadRetries < 3) {
                    webLoadRetries++;
                    Log.w(TAG, "main frame load error, retry " + webLoadRetries, null);
                    view.postDelayed(() -> view.loadUrl(serverUrl), 1500);
                } else {
                    finishNativeSplash();
                    showError(new RuntimeException("页面加载失败：" + error.getDescription()));
                }
            }
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                String current = Uri.parse(view.getUrl() == null ? "" : view.getUrl()).getHost();
                if (host != null && host.equals(current)) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); } catch (Exception ignored) { }
                return true;
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view,
                                                       ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(Intent.createChooser(intent, "选择书稿"), FILE_CHOOSER);
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
                return true;
            }
        });
        webView.setDownloadListener(new DownloadListener() {
            @Override public void onDownloadStart(String url, String userAgent, String disposition,
                                                   String mime, long length) {
                if (url == null || url.startsWith("blob:")) return;
                try {
                    String absolute = url;
                    if (!url.matches("(?i)^https?://.*")) {
                        absolute = new java.net.URL(new java.net.URL(webView.getUrl()), url).toString();
                    }
                    if (mime == null || mime.isEmpty()) mime = "application/octet-stream";
                    String name = URLUtil.guessFileName(absolute, disposition, mime);
                    DownloadManager.Request req = new DownloadManager.Request(Uri.parse(absolute));
                    req.setMimeType(mime);
                    req.addRequestHeader("User-Agent", userAgent);
                    String cookie = CookieManager.getInstance().getCookie(absolute);
                    if (cookie != null) req.addRequestHeader("Cookie", cookie);
                    req.setNotificationVisibility(
                            DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    dm.enqueue(req);
                    Toast.makeText(MainActivity.this, "开始下载：" + name, Toast.LENGTH_LONG).show();
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "下载失败：" + e.getMessage(),
                            Toast.LENGTH_LONG).show();
                }
            }
        });

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.WHITE);
        webView.setBackgroundColor(Color.WHITE);
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        // Keep the animated native splash over the WebView until the page is
        // ready. The page's own splash is then suppressed, so the image appears once.
        if (splashRoot != null) {
            if (splashRoot.getParent() instanceof ViewGroup) {
                ((ViewGroup) splashRoot.getParent()).removeView(splashRoot);
            }
            splashRoot.setAlpha(1f);
            splashRoot.setTranslationY(0f);
            root.addView(splashRoot, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        }
        ViewCompat.setOnApplyWindowInsetsListener(root, (view, windowInsets) -> {
            Insets bars = windowInsets.getInsets(
                    WindowInsetsCompat.Type.systemBars()
                            | WindowInsetsCompat.Type.displayCutout());
            insetTop = bars.top;
            insetBottom = bars.bottom;
            applyInsetsToPage();
            return windowInsets;
        });
        ViewCompat.requestApplyInsets(root);
        setContentView(root);
        webView.addJavascriptInterface(new AndroidBack(), "AndroidBack");
        webView.addJavascriptInterface(new AndroidShare(), "AndroidShare");
        webView.addJavascriptInterface(new AndroidBackground(), "AndroidBackground");
        webView.loadUrl(url);
    }

    private void maybeRequestBatteryWhitelist() {
        maybeRequestBatteryWhitelist(false);
    }

    private void maybeRequestBatteryWhitelist(boolean force) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return;
        try {
            android.os.PowerManager pm = (android.os.PowerManager)
                    getSystemService(Context.POWER_SERVICE);
            if (pm != null && pm.isIgnoringBatteryOptimizations(getPackageName())) return;
            android.content.SharedPreferences prefs =
                    getSharedPreferences("et_prefs", MODE_PRIVATE);
            if (!force && prefs.getBoolean("battery_prompted", false)) return;
            prefs.edit().putBoolean("battery_prompted", true).apply();
            Intent intent = new Intent(
                    android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception e) {
            Log.w(TAG, "cannot open battery optimization settings", e);
        }
    }

    private class AndroidBackground {
        @JavascriptInterface public void start(String bookId) {
            if (bookId == null || bookId.isEmpty() || serverUrl.isEmpty()) return;
            final String id = bookId;
            final String server = serverUrl;
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    if (Build.VERSION.SDK_INT >= 33
                            && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                            != PackageManager.PERMISSION_GRANTED) {
                        // Ask notification permission first; battery prompt is chained
                        // on permission result so the two system dialogs never collide.
                        requestPermissions(
                                new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4301);
                    } else {
                        maybeRequestBatteryWhitelist(false);
                    }
                    Intent service = new Intent(MainActivity.this, TranslationService.class)
                            .setAction(TranslationService.ACTION_START)
                            .putExtra(TranslationService.EXTRA_BOOK, id)
                            .putExtra(TranslationService.EXTRA_SERVER, server);
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                            startForegroundService(service);
                        } else {
                            startService(service);
                        }
                    } catch (Exception e) {
                        Log.w(TAG, "cannot start translation service", e);
                    }
                }
            });
        }

        @JavascriptInterface public void watch(String kind, String bookId) {
            if (kind == null || serverUrl.isEmpty()) return;
            final String k = kind;
            final String b = bookId == null ? "" : bookId;
            final String server = serverUrl;
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    if (Build.VERSION.SDK_INT >= 33
                            && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                            != PackageManager.PERMISSION_GRANTED) {
                        requestPermissions(
                                new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4301);
                    }
                    Intent service = new Intent(MainActivity.this, TaskWatchService.class)
                            .setAction(TaskWatchService.ACTION_START)
                            .putExtra(TaskWatchService.EXTRA_KIND, k)
                            .putExtra(TaskWatchService.EXTRA_BOOK, b)
                            .putExtra(TaskWatchService.EXTRA_SERVER, server);
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                            startForegroundService(service);
                        } else {
                            startService(service);
                        }
                    } catch (Exception e) {
                        Log.w(TAG, "cannot start task watch", e);
                    }
                }
            });
        }

        @JavascriptInterface public boolean isIgnoringBatteryOptimizations() {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true;
            android.os.PowerManager pm = (android.os.PowerManager)
                    getSystemService(Context.POWER_SERVICE);
            return pm != null && pm.isIgnoringBatteryOptimizations(getPackageName());
        }

        @JavascriptInterface public void requestIgnoreBatteryOptimizations() {
            runOnUiThread(() -> maybeRequestBatteryWhitelist(true));
        }

        @JavascriptInterface public void notifyWarning(String kind, String title, String body) {
            final String k = kind == null ? "network" : kind;
            final String t = title == null ? "电子书翻译台" : title;
            final String b = body == null ? "" : body;
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    if (Build.VERSION.SDK_INT >= 33
                            && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                            != PackageManager.PERMISSION_GRANTED) {
                        return;
                    }
                    try {
                        NotificationManager nm = (NotificationManager)
                                getSystemService(Context.NOTIFICATION_SERVICE);
                        String channelId = "warnings";
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                            NotificationChannel channel = new NotificationChannel(
                                    channelId, "网络与消耗提醒",
                                    NotificationManager.IMPORTANCE_DEFAULT);
                            channel.setDescription("网络不稳定和 Token 消耗过高的提醒");
                            nm.createNotificationChannel(channel);
                        }
                        Intent open = new Intent(MainActivity.this, MainActivity.class)
                                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP
                                        | Intent.FLAG_ACTIVITY_CLEAR_TOP);
                        PendingIntent pi = PendingIntent.getActivity(
                                MainActivity.this, 0, open,
                                PendingIntent.FLAG_UPDATE_CURRENT
                                        | PendingIntent.FLAG_IMMUTABLE);
                        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                                ? new Notification.Builder(MainActivity.this, channelId)
                                : new Notification.Builder(MainActivity.this);
                        builder.setSmallIcon(R.drawable.ic_stat_translate)
                                .setContentTitle(t)
                                .setContentText(b)
                                .setStyle(new Notification.BigTextStyle().bigText(b))
                                .setContentIntent(pi)
                                .setAutoCancel(true)
                                .setCategory(Notification.CATEGORY_REMINDER);
                        nm.notify("token".equals(k) ? 4301 : 4300, builder.build());
                    } catch (Exception e) {
                        Log.w(TAG, "cannot post warning notification", e);
                    }
                }
            });
        }

        @JavascriptInterface public void stopWatch(String kind) {
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    try {
                        stopService(new Intent(MainActivity.this, TaskWatchService.class));
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface public void stop() {
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    try {
                        getSharedPreferences("translation_service", MODE_PRIVATE)
                                .edit().clear().apply();
                        stopService(new Intent(MainActivity.this, TranslationService.class));
                    } catch (Exception ignored) {
                    }
                }
            });
        }
    }

    private class AndroidShare {
        @JavascriptInterface public void shareFile(String url, String name) {
            launchFileIntent(url, name, false);
        }

        @JavascriptInterface public void openFile(String url, String name) {
            launchFileIntent(url, name, true);
        }

        private void launchFileIntent(String url, String name, boolean viewMode) {
            new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        String path = url;
                        if (path == null) throw new Exception("没有文件地址");
                        if (path.startsWith("/")) path = "http://127.0.0.1:18765" + path;
                        HttpURLConnection conn = (HttpURLConnection) new URL(path).openConnection();
                        conn.setConnectTimeout(15000);
                        conn.setReadTimeout(60000);
                        conn.setRequestProperty("User-Agent", "EbookTranslatorOffline");
                        File dir = new File(getCacheDir(), "shared");
                        if (!dir.exists() && !dir.mkdirs()) throw new Exception("无法创建缓存目录");
                        String safe = (name == null || name.trim().isEmpty()) ? "ebook.epub" : name.trim();
                        safe = safe.replaceAll("[\\/:*?\"<>|]+", "_");
                        File out = new File(dir, safe);
                        try (InputStream in = conn.getInputStream();
                             FileOutputStream fos = new FileOutputStream(out)) {
                            byte[] buf = new byte[65536];
                            int n;
                            while ((n = in.read(buf)) > 0) fos.write(buf, 0, n);
                        }
                        String lower = safe.toLowerCase();
                        String mime = "application/octet-stream";
                        if (lower.endsWith(".epub")) mime = "application/epub+zip";
                        else if (lower.endsWith(".pdf")) mime = "application/pdf";
                        else if (lower.endsWith(".docx")) mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
                        else if (lower.endsWith(".txt") || lower.endsWith(".md")) mime = "text/plain";
                        else if (lower.endsWith(".html") || lower.endsWith(".htm")) mime = "text/html";
                        Uri uri = FileProvider.getUriForFile(MainActivity.this,
                                getPackageName() + ".fileprovider", out);
                        Intent target = new Intent(viewMode ? Intent.ACTION_VIEW : Intent.ACTION_SEND);
                        if (viewMode) {
                            target.setDataAndType(uri, mime);
                        } else {
                            target.setType(mime);
                            target.putExtra(Intent.EXTRA_STREAM, uri);
                        }
                        target.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                        String title = viewMode ? "选择打开方式" : "分享文件";
                        runOnUiThread(new Runnable() {
                            @Override public void run() {
                                try {
                                    startActivity(Intent.createChooser(target, title));
                                } catch (Exception ex) {
                                    Toast.makeText(MainActivity.this,
                                            "未找到可打开该格式的阅读器，可改为分享或下载",
                                            Toast.LENGTH_LONG).show();
                                }
                            }
                        });
                    } catch (Exception e) {
                        runOnUiThread(new Runnable() {
                            @Override public void run() {
                                Toast.makeText(MainActivity.this,
                                        (viewMode ? "打开失败：" : "分享失败：") + e.getMessage(),
                                        Toast.LENGTH_LONG).show();
                            }
                        });
                    }
                }
            }, viewMode ? "open-file" : "share-file").start();
        }
    }

    private class AndroidBack {
        @JavascriptInterface public void exitApp() {
            runOnUiThread(new Runnable() {
                @Override public void run() { finish(); }
            });
        }
    }

    private void showExitDialog() {
        if (exitDialog != null && exitDialog.isShowing()) return;
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("退出电子书翻译台？");
        b.setMessage("当前项目会自动保存。确定退出应用吗？");
        b.setNegativeButton("取消", null);
        b.setPositiveButton("退出", new android.content.DialogInterface.OnClickListener() {
            @Override public void onClick(android.content.DialogInterface dialog, int which) {
                finish();
            }
        });
        exitDialog = b.create();
        exitDialog.setOnDismissListener(new android.content.DialogInterface.OnDismissListener() {
            @Override public void onDismiss(android.content.DialogInterface dialog) { exitDialog = null; }
        });
        exitDialog.show();
        if (exitDialog.getButton(AlertDialog.BUTTON_POSITIVE) != null) {
            exitDialog.getButton(AlertDialog.BUTTON_POSITIVE).setTextColor(Color.rgb(31, 111, 158));
        }
        if (exitDialog.getButton(AlertDialog.BUTTON_NEGATIVE) != null) {
            exitDialog.getButton(AlertDialog.BUTTON_NEGATIVE).setTextColor(Color.rgb(90, 105, 115));
        }
    }

    @Override public void onBackPressed() {
        if (webView == null || !pageReady) { showExitDialog(); return; }
        webView.evaluateJavascript(
                "(function(){try{if(window.ETMobileBack)ETMobileBack();}catch(e){}})()", null);
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER) {
            if (fileCallback == null) return;
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    int count = data.getClipData().getItemCount();
                    results = new Uri[count];
                    for (int i = 0; i < count; i++) results[i] = data.getClipData().getItemAt(i).getUri();
                } else if (data.getData() != null) {
                    results = new Uri[]{data.getData()};
                }
            }
            fileCallback.onReceiveValue(results);
            fileCallback = null;
        } else {
            super.onActivityResult(requestCode, resultCode, data);
        }
    }

    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == 4301) {
            maybeRequestBatteryWhitelist(false);
        }
    }

    @Override protected void onStart() {
        super.onStart();
        if (webView != null) {
            webView.onResume();
            webView.resumeTimers();
            if (pageReady) {
                webView.evaluateJavascript(
                        "(function(){try{if(typeof pollTask==='function'&&S&&S.taskRunning)pollTask();"
                                + "if(typeof updateAndroidBatteryHint==='function')updateAndroidBatteryHint();}catch(e){}})()",
                        null);
                new Thread(new Runnable() {
                    @Override public void run() {
                        boolean alive = false;
                        try (java.net.Socket s = new java.net.Socket()) {
                            s.connect(new java.net.InetSocketAddress("127.0.0.1", 18765), 800);
                            alive = true;
                        } catch (Exception ignored) {
                            alive = false;
                        }
                        if (alive) return;
                        try {
                            startService(new Intent(MainActivity.this, EngineService.class));
                            waitForEngineServer("127.0.0.1", 18765, 30000);
                            runOnUiThread(() -> {
                                if (webView != null) webView.reload();
                            });
                        } catch (Throwable e) {
                            Log.w(TAG, "engine health check failed", e);
                        }
                    }
                }, "engine-health").start();
            }
        }
    }

    @Override protected void onStop() {
        // Background translation/AI review/template learning live in foreground
        // services. Pausing the WebView stops its polling timers and rendering.
        if (webView != null) {
            webView.onPause();
            webView.pauseTimers();
        }
        super.onStop();
    }

    @Override protected void onDestroy() {
        if (webView != null) { webView.destroy(); webView = null; }
        super.onDestroy();
    }

    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }
}

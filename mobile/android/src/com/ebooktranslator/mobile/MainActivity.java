package com.ebooktranslator.mobile;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.text.InputType;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

public class MainActivity extends Activity {
    private static final String PREFS = "ebook_translator";
    private static final String KEY_URL = "server_url";
    private static final int FILE_CHOOSER = 4101;
    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.WHITE);
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        showSetup(null);
    }

    private String defaultUrl() {
        String model = (Build.MODEL == null ? "" : Build.MODEL).toLowerCase();
        String fp = (Build.FINGERPRINT == null ? "" : Build.FINGERPRINT).toLowerCase();
        if (model.contains("sdk_gphone") || model.contains("emulator") || fp.contains("generic")) {
            return "http://10.0.2.2:8765/";
        }
        return "http://192.168.1.2:8765/";
    }

    private String savedUrl() {
        SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
        return p.getString(KEY_URL, defaultUrl());
    }

    private String normalizeUrl(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) return "";
        if (!value.matches("(?i)^https?://.*")) value = "http://" + value;
        if (!value.endsWith("/")) value += "/";
        return value;
    }

    private void showSetup(String error) {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        ScrollView scroll = new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        scroll.setBackgroundColor(Color.rgb(247, 247, 245));
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(24);
        box.setPadding(pad, pad, pad, pad);
        scroll.addView(box, new ScrollView.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = new TextView(this);
        title.setText("电子书翻译台 · 手机端");
        title.setTextSize(24);
        title.setTextColor(Color.rgb(34, 34, 31));
        title.setGravity(Gravity.START);
        box.addView(title);

        TextView intro = new TextView(this);
        intro.setText("手机端连接电脑上运行的完整翻译引擎。电脑端需启动翻译台，并在同一局域网或 USB 调试环境中。手机本身不执行 Python 翻译。");
        intro.setTextSize(14);
        intro.setTextColor(Color.rgb(90, 105, 115));
        intro.setPadding(0, dp(14), 0, dp(14));
        box.addView(intro);

        TextView label = new TextView(this);
        label.setText("电脑端地址");
        label.setTextSize(13);
        label.setTextColor(Color.rgb(80, 100, 112));
        box.addView(label);

        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setText(savedUrl());
        input.setHint("http://192.168.1.10:8765/");
        box.addView(input, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView hint = new TextView(this);
        hint.setText("模拟器：http://10.0.2.2:8765/\n真机：电脑防火墙放行 8765，并填写电脑局域网 IP；建议只在本机/可信局域网使用。");
        hint.setTextSize(12);
        hint.setTextColor(Color.rgb(110, 120, 126));
        hint.setPadding(0, dp(8), 0, dp(16));
        box.addView(hint);

        Button connect = new Button(this);
        connect.setText("连接电脑端");
        connect.setAllCaps(false);
        connect.setTextSize(16);
        connect.setTextColor(Color.WHITE);
        connect.setBackgroundColor(Color.rgb(24, 95, 165));
        connect.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                String url = normalizeUrl(input.getText().toString());
                if (url.isEmpty()) {
                    Toast.makeText(MainActivity.this, "请输入地址", Toast.LENGTH_SHORT).show();
                    return;
                }
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply();
                showWeb(url);
            }
        });
        box.addView(connect, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(52)));

        Button local = new Button(this);
        local.setText("使用模拟器默认地址");
        local.setAllCaps(false);
        local.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                input.setText("http://10.0.2.2:8765/");
                input.setSelection(input.getText().length());
            }
        });
        box.addView(local, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(46)));

        if (error != null && !error.isEmpty()) {
            TextView err = new TextView(this);
            err.setText(error);
            err.setTextColor(Color.rgb(160, 60, 60));
            err.setTextSize(13);
            err.setPadding(0, dp(12), 0, 0);
            box.addView(err);
        }
        setContentView(scroll);
    }

    private void showWeb(String url) {
        webView = new WebView(this);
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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.KITKAT) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                String current = Uri.parse(view.getUrl() == null ? "" : view.getUrl()).getHost();
                if (host != null && host.equals(current)) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) { }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (request.isForMainFrame()) {
                    Toast.makeText(MainActivity.this,
                            "无法连接电脑端，请检查地址与电脑上的翻译台。",
                            Toast.LENGTH_LONG).show();
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view,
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
            @Override
            public void onDownloadStart(String url, String userAgent, String disposition,
                                        String mime, long length) {
                if (url == null || url.startsWith("blob:")) return;
                try {
                    String absolute = url;
                    if (!url.matches("(?i)^https?://.*")) {
                        absolute = new java.net.URL(new java.net.URL(viewBase()), url).toString();
                    }
                    if (mime == null || mime.isEmpty()) mime = "application/octet-stream";
                    String name = URLUtil.guessFileName(absolute, disposition, mime);
                    DownloadManager.Request request = new DownloadManager.Request(Uri.parse(absolute));
                    request.setMimeType(mime);
                    request.addRequestHeader("User-Agent", userAgent);
                    String cookie = CookieManager.getInstance().getCookie(absolute);
                    if (cookie != null) request.addRequestHeader("Cookie", cookie);
                    request.setNotificationVisibility(
                            DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    dm.enqueue(request);
                    Toast.makeText(MainActivity.this, "开始下载：" + name, Toast.LENGTH_LONG).show();
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "下载失败：" + e.getMessage(),
                            Toast.LENGTH_LONG).show();
                }
            }
        });

        FrameLayout root = new FrameLayout(this);
        root.setFitsSystemWindows(true);
        webView.setFitsSystemWindows(true);
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(buildOverflowButton(), overflowParams());
        setContentView(root);
        webView.loadUrl(url);
    }

    private TextView buildOverflowButton() {
        TextView button = new TextView(this);
        button.setText("⋮");
        button.setTextSize(23);
        button.setTextColor(Color.rgb(55, 78, 94));
        button.setGravity(Gravity.CENTER);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.argb(220, 255, 255, 255));
        bg.setCornerRadius(dp(22));
        bg.setStroke(dp(1), Color.argb(160, 120, 155, 178));
        button.setBackground(bg);
        button.setElevation(dp(4));
        button.setAlpha(0.72f);
        button.setContentDescription("菜单");
        button.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showOverflow(v); }
        });
        return button;
    }

    private FrameLayout.LayoutParams overflowParams() {
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(dp(38), dp(38),
                Gravity.TOP | Gravity.END);
        lp.setMargins(0, dp(8), dp(8), 0);
        return lp;
    }

    private void showOverflow(View anchor) {
        PopupMenu popup = new PopupMenu(this, anchor);
        popup.getMenu().add(0, 1, 0, "服务器设置");
        popup.getMenu().add(0, 2, 1, "刷新");
        popup.setOnMenuItemClickListener(new PopupMenu.OnMenuItemClickListener() {
            @Override public boolean onMenuItemClick(MenuItem item) {
                if (item.getItemId() == 1) { showSetup(null); return true; }
                if (item.getItemId() == 2 && webView != null) { webView.reload(); return true; }
                return false;
            }
        });
        popup.show();
    }

    private String viewBase() {
        return webView != null && webView.getUrl() != null ? webView.getUrl() : savedUrl();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER) {
            if (fileCallback == null) return;
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    int count = data.getClipData().getItemCount();
                    results = new Uri[count];
                    for (int i = 0; i < count; i++) {
                        results[i] = data.getClipData().getItemAt(i).getUri();
                    }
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

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}

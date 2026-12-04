package com.ebooktranslator.offline;

import android.app.Service;
import android.content.Intent;
import android.os.IBinder;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/**
 * Dedicated :engine process host for Chaquopy Python and the local FastAPI server.
 * Isolates WebView UI rendering from Python GIL/memory pressure and keeps the
 * translation engine alive even if the UI process is reclaimed in the background.
 */
public class EngineService extends Service {
    private static final String TAG = "EbookEngineService";
    private volatile boolean starting = false;

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        ensureEngineStarted();
        return START_STICKY;
    }

    private void ensureEngineStarted() {
        if (starting) return;
        starting = true;
        new Thread(() -> {
            try {
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(EngineService.this));
                }
                Python.getInstance().getModule("android_server")
                        .callAttr("start", getFilesDir().getAbsolutePath());
            } catch (Throwable e) {
                Log.e(TAG, "failed to start python engine", e);
                starting = false;
            }
        }, "engine-boot").start();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}

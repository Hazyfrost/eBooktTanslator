package com.ebooktranslator.offline;

import android.app.Service;
import android.content.Intent;
import android.os.IBinder;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;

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

    /** Marker file read by MainActivity so boot failures surface instead of hanging. */
    static File bootErrorFile(android.content.Context ctx) {
        return new File(ctx.getFilesDir(), "engine_boot_error.txt");
    }

    private void ensureEngineStarted() {
        if (starting) return;
        starting = true;
        new Thread(() -> {
            File errFile = bootErrorFile(EngineService.this);
            try {
                // Clear any stale failure from a previous run before booting.
                if (errFile.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    errFile.delete();
                }
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(EngineService.this));
                }
                Python.getInstance().getModule("android_server")
                        .callAttr("start", getFilesDir().getAbsolutePath());
                // Boot succeeded: make sure no stale error marker survives.
                if (errFile.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    errFile.delete();
                }
            } catch (Throwable e) {
                Log.e(TAG, "failed to start python engine", e);
                writeBootError(errFile, e);
                starting = false;
            }
        }, "engine-boot").start();
    }

    private void writeBootError(File errFile, Throwable e) {
        try {
            StringWriter sw = new StringWriter();
            e.printStackTrace(new PrintWriter(sw));
            String text = sw.toString();
            if (text.length() > 8000) text = text.substring(0, 8000);
            try (FileOutputStream out = new FileOutputStream(errFile, false)) {
                out.write(text.getBytes(StandardCharsets.UTF_8));
                out.flush();
            }
        } catch (Throwable writeFailure) {
            Log.e(TAG, "cannot persist engine boot error", writeFailure);
        }
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}

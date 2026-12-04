package com.ebooktranslator.offline;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorMatrix;
import android.graphics.ColorMatrixColorFilter;
import android.graphics.Paint;
import android.graphics.pdf.PdfRenderer;
import android.os.ParcelFileDescriptor;

import java.io.ByteArrayOutputStream;
import java.io.File;

/**
 * Native Android PDF page renderer + token-saving image optimizer.
 * Performs blank-page skip, margin cropping, grayscale conversion, downscaling
 * and 2-in-1 vertical stitching in native Bitmap memory with zero Python deps.
 */
public class PdfVisionRenderer {

    public static int pageCount(String pdfPath) throws Exception {
        File file = new File(pdfPath);
        try (ParcelFileDescriptor pfd = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
             PdfRenderer renderer = new PdfRenderer(pfd)) {
            return renderer.getPageCount();
        }
    }

    public static byte[] renderOptimizedPage(String pdfPath, int pageIndex, int maxSide) throws Exception {
        File file = new File(pdfPath);
        try (ParcelFileDescriptor pfd = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
             PdfRenderer renderer = new PdfRenderer(pfd)) {
            if (pageIndex < 0 || pageIndex >= renderer.getPageCount()) {
                return null;
            }
            try (PdfRenderer.Page page = renderer.openPage(pageIndex)) {
                int pw = Math.max(1, page.getWidth());
                int ph = Math.max(1, page.getHeight());
                float scale = Math.min(2.2f, Math.max(1.2f, (float) maxSide / Math.max(pw, ph)));
                int w = Math.max(1, Math.round(pw * scale));
                int h = Math.max(1, Math.round(ph * scale));
                Bitmap bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
                bmp.eraseColor(Color.WHITE);
                page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);

                // Find content bounding box with stride=3 sampling
                int[] rowBuf = new int[w];
                int minX = w, minY = h, maxX = -1, maxY = -1, nonWhite = 0;
                for (int y = 0; y < h; y += 3) {
                    bmp.getPixels(rowBuf, 0, w, 0, y, w, 1);
                    for (int x = 0; x < w; x += 3) {
                        int c = rowBuf[x];
                        int lum = (((c >> 16) & 0xff) * 30 + ((c >> 8) & 0xff) * 59 + (c & 0xff) * 11) / 100;
                        if (lum < 238) {
                            nonWhite++;
                            if (x < minX) minX = x;
                            if (x > maxX) maxX = x;
                            if (y < minY) minY = y;
                            if (y > maxY) maxY = y;
                        }
                    }
                }
                if (nonWhite < 25 || maxX <= minX || maxY <= minY) {
                    bmp.recycle();
                    return null;
                }
                int pad = 16;
                int x0 = Math.max(0, minX - pad);
                int y0 = Math.max(0, minY - pad);
                int x1 = Math.min(w, maxX + pad);
                int y1 = Math.min(h, maxY + pad);
                int cw = Math.max(1, x1 - x0);
                int ch = Math.max(1, y1 - y0);

                float outScale = Math.min(1.0f, (float) maxSide / Math.max(cw, ch));
                int ow = Math.max(1, Math.round(cw * outScale));
                int oh = Math.max(1, Math.round(ch * outScale));

                Bitmap gray = Bitmap.createBitmap(ow, oh, Bitmap.Config.ARGB_8888);
                Canvas canvas = new Canvas(gray);
                Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
                ColorMatrix cm = new ColorMatrix();
                cm.setSaturation(0f);
                paint.setColorFilter(new ColorMatrixColorFilter(cm));
                canvas.drawBitmap(bmp,
                        new android.graphics.Rect(x0, y0, x1, y1),
                        new android.graphics.Rect(0, 0, ow, oh),
                        paint);
                bmp.recycle();

                ByteArrayOutputStream out = new ByteArrayOutputStream();
                gray.compress(Bitmap.CompressFormat.JPEG, 75, out);
                gray.recycle();
                return out.toByteArray();
            }
        }
    }

    public static byte[] stitchTwoPages(byte[] img1, byte[] img2) {
        Bitmap b1 = BitmapFactory.decodeByteArray(img1, 0, img1.length);
        Bitmap b2 = BitmapFactory.decodeByteArray(img2, 0, img2.length);
        int barH = 22;
        int w = Math.max(b1.getWidth(), b2.getWidth());
        int h = b1.getHeight() + barH + b2.getHeight();
        float scale = Math.min(1.0f, 2200f / Math.max(w, h));
        int ow = Math.max(1, Math.round(w * scale));
        int oh = Math.max(1, Math.round(h * scale));

        Bitmap outBmp = Bitmap.createBitmap(ow, oh, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(outBmp);
        canvas.drawColor(Color.WHITE);
        canvas.scale(scale, scale);
        canvas.drawBitmap(b1, 0, 0, null);
        Paint divPaint = new Paint();
        divPaint.setColor(Color.rgb(64, 64, 64));
        canvas.drawRect(0, b1.getHeight(), w, b1.getHeight() + barH, divPaint);
        canvas.drawBitmap(b2, 0, b1.getHeight() + barH, null);
        b1.recycle();
        b2.recycle();

        ByteArrayOutputStream out = new ByteArrayOutputStream();
        outBmp.compress(Bitmap.CompressFormat.JPEG, 75, out);
        outBmp.recycle();
        return out.toByteArray();
    }
}

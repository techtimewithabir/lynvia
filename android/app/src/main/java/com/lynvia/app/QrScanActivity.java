package com.lynvia.app;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.ImageFormat;
import android.graphics.SurfaceTexture;
import android.graphics.Typeface;
import android.hardware.camera2.CameraAccessException;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.media.Image;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.view.Gravity;
import android.view.Surface;
import android.view.TextureView;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.TextView;

import com.google.zxing.BinaryBitmap;
import com.google.zxing.MultiFormatReader;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.Result;
import com.google.zxing.common.HybridBinarizer;

import java.nio.ByteBuffer;
import java.util.Arrays;

/**
 * Real QR scanner: Camera2 preview + YUV frames decoded with ZXing core.
 * Returns the decoded text to MainActivity ("qr" extra).
 */
public class QrScanActivity extends Activity {
    private TextureView preview;
    private CameraDevice camera;
    private CameraCaptureSession session;
    private ImageReader reader;
    private HandlerThread thread;
    private Handler handler;
    private final MultiFormatReader decoder = new MultiFormatReader();
    private volatile boolean done = false;
    private long lastTry = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0xff0b0f1a);
        preview = new TextureView(this);
        root.addView(preview, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        TextView hint = new TextView(this);
        hint.setText("Point the camera at the QR code on your PC");
        hint.setTextColor(0xffffffff);
        hint.setTextSize(15);
        try { // Inter everywhere, same bundled font as the WebView UI
            hint.setTypeface(Typeface.createFromAsset(getAssets(), "ui/inter.ttf"));
        } catch (Exception ignored) {}
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(48, 36, 48, 36);
        FrameLayout.LayoutParams hp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hp.gravity = Gravity.BOTTOM;
        root.addView(hint, hp);
        setContentView(root);

        preview.setSurfaceTextureListener(new TextureView.SurfaceTextureListener() {
            @Override public void onSurfaceTextureAvailable(SurfaceTexture st, int w, int h) {
                openCamera(w, h);
            }
            @Override public void onSurfaceTextureSizeChanged(SurfaceTexture st, int w, int h) {}
            @Override public boolean onSurfaceTextureDestroyed(SurfaceTexture st) { return true; }
            @Override public void onSurfaceTextureUpdated(SurfaceTexture st) {}
        });
    }

    private void openCamera(int w, int h) {
        thread = new HandlerThread("lynvia-qr");
        thread.start();
        handler = new Handler(thread.getLooper());
        CameraManager cm = (CameraManager) getSystemService(Context.CAMERA_SERVICE);
        try {
            String backId = null;
            for (String id : cm.getCameraIdList()) {
                CameraCharacteristics cc = cm.getCameraCharacteristics(id);
                Integer facing = cc.get(CameraCharacteristics.LENS_FACING);
                if (facing != null && facing == CameraCharacteristics.LENS_FACING_BACK) {
                    backId = id; break;
                }
                if (backId == null) backId = id;
            }
            if (backId == null) { finish(); return; }
            reader = ImageReader.newInstance(1280, 720, ImageFormat.YUV_420_888, 2);
            reader.setOnImageAvailableListener(this::onFrame, handler);
            cm.openCamera(backId, new CameraDevice.StateCallback() {
                @Override public void onOpened(CameraDevice cam) {
                    camera = cam;
                    startPreview();
                }
                @Override public void onDisconnected(CameraDevice cam) { cam.close(); }
                @Override public void onError(CameraDevice cam, int error) {
                    cam.close(); finish();
                }
            }, handler);
        } catch (CameraAccessException | SecurityException e) {
            finish();
        }
    }

    private void startPreview() {
        try {
            SurfaceTexture st = preview.getSurfaceTexture();
            st.setDefaultBufferSize(Math.max(720, preview.getWidth()),
                    Math.max(1280, preview.getHeight()));
            Surface previewSurface = new Surface(st);
            camera.createCaptureSession(
                    Arrays.asList(previewSurface, reader.getSurface()),
                    new CameraCaptureSession.StateCallback() {
                        @Override public void onConfigured(CameraCaptureSession s) {
                            session = s;
                            try {
                                CaptureRequest.Builder b = camera.createCaptureRequest(
                                        CameraDevice.TEMPLATE_PREVIEW);
                                b.addTarget(previewSurface);
                                b.addTarget(reader.getSurface());
                                b.set(CaptureRequest.CONTROL_AF_MODE,
                                        CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE);
                                s.setRepeatingRequest(b.build(), null, handler);
                            } catch (CameraAccessException ignored) {}
                        }
                        @Override public void onConfigureFailed(CameraCaptureSession s) {
                            finish();
                        }
                    }, handler);
        } catch (CameraAccessException e) {
            finish();
        }
    }

    private void onFrame(ImageReader r) {
        Image img = null;
        try {
            img = r.acquireLatestImage();
            if (img == null || done) return;
            long now = System.currentTimeMillis();
            if (now - lastTry < 120) return; // ~8 decode attempts/sec
            lastTry = now;
            Image.Plane plane = img.getPlanes()[0];
            ByteBuffer buf = plane.getBuffer();
            int rowStride = plane.getRowStride();
            int width = img.getWidth(), height = img.getHeight();
            byte[] yuv = new byte[rowStride * height];
            buf.get(yuv, 0, Math.min(yuv.length, buf.remaining()));
            PlanarYUVLuminanceSource source = new PlanarYUVLuminanceSource(
                    yuv, rowStride, height, 0, 0, width, height, false);
            BinaryBitmap bitmap = new BinaryBitmap(new HybridBinarizer(source));
            Result result = decoder.decodeWithState(bitmap);
            if (result != null && result.getText() != null) {
                done = true;
                Intent data = new Intent();
                data.putExtra("qr", result.getText());
                setResult(RESULT_OK, data);
                finish();
            }
        } catch (Exception ignored) {
            // no code in this frame: keep scanning
        } finally {
            if (img != null) img.close();
            decoder.reset();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        try { if (session != null) session.close(); } catch (Exception ignored) {}
        try { if (camera != null) camera.close(); } catch (Exception ignored) {}
        try { if (reader != null) reader.close(); } catch (Exception ignored) {}
        session = null; camera = null; reader = null;
        if (thread != null) { thread.quitSafely(); thread = null; }
    }
}

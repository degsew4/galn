package app.galn.teacher;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.print.PrintAttributes;
import android.print.PrintManager;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;

/** Shows the GALN pages that are packed inside the app, and gives them a few phone abilities. */
public class MainActivity extends Activity {
    /** An address Google reserves for files packed in apps; it never leaves the phone. */
    private static final String HOST = "appassets.androidplatform.net";
    /** Pages may load only the app's own files, and connect only to the AI service and to new content on GitHub. */
    private static final String CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            + "connect-src 'self' https://api.anthropic.com https://raw.githubusercontent.com; object-src 'none'; base-uri 'none'; frame-src 'none'; form-action 'none'";
    private static final int SAVE = 1, OPEN = 2;
    private static final int MAX_FILE = 100_000_000;

    private WebView web;
    private Updater updater;
    private volatile boolean working;
    /** We opened another screen (share, files, print), so the person is about to come back. */
    private boolean comingBack;
    private final Handler later = new Handler(Looper.getMainLooper());
    private volatile String fileToSave = "", fileOpened = "";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.sheet));
        if (Build.VERSION.SDK_INT >= 30) {
            // Android 15 draws apps behind the system bars and the keyboard, so leave room for them.
            root.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        setContentView(root);

        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) WebView.setWebContentsDebuggingEnabled(true);
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.sheet));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.addJavascriptInterface(new Phone(), "GalnPhone");
        web.setWebViewClient(new Pages());
        root.addView(web);
        web.loadUrl("https://" + HOST + "/");
        updater = new Updater(this);
    }

    @Override
    protected void onStart() {
        super.onStart();
        comingBack = false;
        later.removeCallbacksAndMessages(null);
        updater.check(false, this::tellAboutUpdate);
    }

    @Override
    protected void onStop() {
        super.onStop();
        // Installing closes the app, so do it only once the person has left it and nothing is being written.
        if (!comingBack) later.postDelayed(() -> {
            if (!working && updater.canInstallQuietly()) updater.install(true);
        }, 4000);
    }

    private void tellAboutUpdate() {
        runOnUiThread(() -> web.evaluateJavascript("window.dispatchEvent(new Event('galn-update'))", null));
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else moveTaskToBack(true); // keep the page, and any lesson being written
    }

    @Override
    protected void onDestroy() {
        stopService(new Intent(this, WorkService.class));
        ((FrameLayout) web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }

    private class Pages extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            Uri u = r.getUrl();
            if (!HOST.equals(u.getHost())) return null;
            String path = "/".equals(u.getPath()) ? "/index.html" : u.getPath();
            Map<String, String> headers = new HashMap<>();
            headers.put("Content-Security-Policy", CSP);
            headers.put("X-Content-Type-Options", "nosniff");
            headers.put("Cache-Control", "no-store");
            try {
                return new WebResourceResponse(type(path), "utf-8", 200, "OK", headers, getAssets().open("www" + path));
            } catch (IOException e) {
                return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", headers, new ByteArrayInputStream(new byte[0]));
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            Uri u = r.getUrl();
            if ("https".equals(u.getScheme()) && HOST.equals(u.getHost())) return false;
            if ("https".equals(u.getScheme()) || "http".equals(u.getScheme())) start(new Intent(Intent.ACTION_VIEW, u));
            return true; // everything else opens in the browser, never inside the app
        }

        @Override
        public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
            recreate();
            return true;
        }

        private String type(String path) {
            if (path.endsWith(".html")) return "text/html";
            if (path.endsWith(".js")) return "text/javascript";
            if (path.endsWith(".css")) return "text/css";
            if (path.endsWith(".svg")) return "image/svg+xml";
            if (path.endsWith(".woff2")) return "font/woff2";
            return "text/plain";
        }
    }

    private void start(Intent i) {
        comingBack = true;
        try {
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            say("אין בטלפון אפליקציה שיכולה לפתוח את זה");
        }
    }

    private void say(String text) {
        runOnUiThread(() -> Toast.makeText(this, text, Toast.LENGTH_LONG).show());
    }

    /** What the pages can ask of the phone. Only the packed pages ever load here, so only they can call it. */
    private class Phone {
        private final KeyStorage keys = new KeyStorage(MainActivity.this);

        @JavascriptInterface
        public String getKey() {
            return keys.load();
        }

        @JavascriptInterface
        public boolean setKey(String key) {
            return keys.save(key);
        }

        @JavascriptInterface
        public void working(boolean on) {
            working = on;
            runOnUiThread(() -> {
                Intent i = new Intent(MainActivity.this, WorkService.class);
                try {
                    if (on) startService(i);
                    else stopService(i);
                } catch (IllegalStateException e) {
                    // Started from the background: the work still runs, just without the extra protection.
                }
            });
        }

        @JavascriptInterface
        public String updateState() {
            return updater.state();
        }

        @JavascriptInterface
        public void checkUpdate() {
            updater.check(true, MainActivity.this::tellAboutUpdate);
        }

        @JavascriptInterface
        public boolean installUpdate() {
            if (!updater.allowed()) {
                runOnUiThread(() -> start(updater.permissionPage()));
                return false;
            }
            updater.install(false);
            return true;
        }

        @JavascriptInterface
        public void share(String title, String text) {
            Intent i = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_SUBJECT, title).putExtra(Intent.EXTRA_TEXT, text);
            runOnUiThread(() -> start(Intent.createChooser(i, null)));
        }

        @JavascriptInterface
        public void print(String title) {
            comingBack = true;
            runOnUiThread(() -> getSystemService(PrintManager.class).print(title, web.createPrintDocumentAdapter(title), new PrintAttributes.Builder().build()));
        }

        @JavascriptInterface
        public void saveFile(String name, String content) {
            fileToSave = content;
            pick(new Intent(Intent.ACTION_CREATE_DOCUMENT).setType("application/json").putExtra(Intent.EXTRA_TITLE, name), SAVE);
        }

        @JavascriptInterface
        public void openFile() {
            pick(new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("*/*"), OPEN);
        }

        @JavascriptInterface
        public String takeFile() {
            String f = fileOpened;
            fileOpened = "";
            return f;
        }
    }

    @SuppressWarnings("deprecation")
    private void pick(Intent i, int code) {
        runOnUiThread(() -> {
            comingBack = true;
            try {
                startActivityForResult(i.addCategory(Intent.CATEGORY_OPENABLE), code);
            } catch (ActivityNotFoundException e) {
                say("אין בטלפון אפליקציית קבצים");
            }
        });
    }

    @Override
    @SuppressWarnings("deprecation")
    protected void onActivityResult(int code, int result, Intent data) {
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        Uri file = data.getData();
        new Thread(() -> {
            try {
                if (code == SAVE) {
                    try (OutputStream out = getContentResolver().openOutputStream(file, "wt")) {
                        out.write(fileToSave.getBytes(StandardCharsets.UTF_8));
                    }
                    fileToSave = "";
                    say("הגיבוי נשמר");
                } else {
                    ByteArrayOutputStream all = new ByteArrayOutputStream();
                    try (InputStream in = getContentResolver().openInputStream(file)) {
                        byte[] part = new byte[65536];
                        for (int n; (n = in.read(part)) > 0; ) {
                            all.write(part, 0, n);
                            if (all.size() > MAX_FILE) throw new IOException("too big");
                        }
                    }
                    fileOpened = new String(all.toByteArray(), StandardCharsets.UTF_8);
                    runOnUiThread(() -> web.evaluateJavascript("window.galnFile && galnFile()", null));
                }
            } catch (IOException | RuntimeException e) {
                say(code == SAVE ? "הגיבוי לא נשמר. נסו מיקום אחר." : "לא הצלחנו לקרוא את הקובץ");
            }
        }).start();
    }
}

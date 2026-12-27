package app.galn.teacher;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.util.Log;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * Finds new versions on GitHub, downloads them and installs them.
 * Android itself refuses an update that is not signed with the same key as the installed app.
 */
class Updater {
    private static final long EVERY = 6 * 3600 * 1000L;
    private final Context app;
    private final SharedPreferences prefs;
    private volatile File ready;
    private volatile int readyVersion;
    private volatile boolean checking;
    /** Android asked for the person's approval, so installing quietly will not work for this version. */
    static volatile boolean needsTap;

    Updater(Context c) {
        app = c.getApplicationContext();
        prefs = app.getSharedPreferences("update", Context.MODE_PRIVATE);
    }

    int installed() {
        try {
            return (int) app.getPackageManager().getPackageInfo(app.getPackageName(), 0).getLongVersionCode();
        } catch (Exception e) {
            return Integer.MAX_VALUE;
        }
    }

    /** "current", "checking", "ready" or "offline", for the pages to show. */
    synchronized String state() {
        String s = checking ? "checking" : ready != null ? "ready" : prefs.getBoolean("failed", false) ? "offline" : "current";
        return "{\"state\":\"" + s + "\",\"installed\":" + installed() + ",\"version\":" + readyVersion + "}";
    }

    synchronized void check(boolean now, Runnable done) {
        if (checking || ready != null || (!now && System.currentTimeMillis() - prefs.getLong("at", 0) < EVERY)) return;
        checking = true;
        new Thread(() -> {
            boolean failed = false;
            try {
                find();
            } catch (Exception e) {
                failed = true;
                Log.w("GALN", "no update: " + e);
            }
            prefs.edit().putLong("at", failed ? 0 : System.currentTimeMillis()).putBoolean("failed", failed).apply();
            checking = false;
            done.run();
        }).start();
    }

    private void find() throws Exception {
        String repo = new JSONObject(text(app.getAssets().open("www/repo.json"))).getString("repo");
        String base = "https://github.com/" + repo + "/releases/latest/download/";
        JSONObject latest;
        try (InputStream in = open(base + "latest.json")) {
            latest = new JSONObject(text(in));
        }
        int version = latest.getInt("version");
        File folder = new File(app.getCacheDir(), "update"), apk = new File(folder, version + ".apk");
        File[] old = folder.listFiles();
        if (old != null) for (File f : old) if (!f.equals(apk)) f.delete();
        if (version <= installed()) return;
        String wanted = latest.getString("apk_sha256");
        if (!apk.exists() || !wanted.equals(sha256(apk))) {
            folder.mkdirs();
            File part = new File(folder, "part");
            try (InputStream in = open(base + "GALN.apk"); OutputStream out = new FileOutputStream(part)) {
                copy(in, out);
            }
            if (!wanted.equals(sha256(part))) throw new IOException("the downloaded file is damaged");
            if (!part.renameTo(apk)) throw new IOException("could not keep the file");
        }
        readyVersion = version;
        ready = apk;
    }

    boolean allowed() {
        return app.getPackageManager().canRequestPackageInstalls();
    }

    Intent permissionPage() {
        return new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + app.getPackageName()));
    }

    /** From Android 12 an app may update itself without asking, once the person has allowed it to install. */
    boolean canInstallQuietly() {
        return ready != null && Build.VERSION.SDK_INT >= 31 && allowed() && !needsTap;
    }

    void install(boolean quiet) {
        File apk = ready;
        if (apk == null) return;
        new Thread(() -> {
            PackageInstaller installer = app.getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            p.setAppPackageName(app.getPackageName());
            if (Build.VERSION.SDK_INT >= 31) p.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            int id = -1;
            try {
                id = installer.createSession(p);
                try (PackageInstaller.Session s = installer.openSession(id)) {
                    try (InputStream in = new FileInputStream(apk); OutputStream out = s.openWrite("GALN", 0, apk.length())) {
                        copy(in, out);
                        s.fsync(out);
                    }
                    Intent result = new Intent(app, UpdateReceiver.class).putExtra("quiet", quiet);
                    // Android fills in the result, so this one intent has to be mutable. It can only reach our own receiver.
                    int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
                    s.commit(PendingIntent.getBroadcast(app, 0, result, flags).getIntentSender());
                }
            } catch (IOException | RuntimeException e) {
                Log.e("GALN", "could not install the update", e);
                if (id != -1) try { installer.abandonSession(id); } catch (RuntimeException ignored) { }
            }
        }).start();
    }

    private static InputStream open(String url) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection(); // follows GitHub's redirect; stays on https
        c.setConnectTimeout(20000);
        c.setReadTimeout(60000);
        if (c.getResponseCode() != 200) throw new IOException("answer " + c.getResponseCode());
        return c.getInputStream();
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] part = new byte[65536];
        for (int n; (n = in.read(part)) > 0; ) out.write(part, 0, n);
    }

    private static String text(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        copy(in, out);
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String sha256(File f) throws Exception {
        MessageDigest d = MessageDigest.getInstance("SHA-256");
        try (InputStream in = new FileInputStream(f)) {
            byte[] part = new byte[65536];
            for (int n; (n = in.read(part)) > 0; ) d.update(part, 0, n);
        }
        StringBuilder s = new StringBuilder();
        for (byte b : d.digest()) s.append(String.format("%02x", b));
        return s.toString();
    }
}

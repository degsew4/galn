package app.galn.teacher;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import android.util.Log;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Keeps the API key encrypted. The encryption key lives in Android's Keystore and cannot be copied off the phone. */
class KeyStorage {
    private static final String STORE = "AndroidKeyStore", ALIAS = "galn", MODE = "AES/GCM/NoPadding";
    private final SharedPreferences prefs;

    KeyStorage(Context c) {
        prefs = c.getSharedPreferences("key", Context.MODE_PRIVATE);
    }

    private SecretKey secret() throws GeneralSecurityException, java.io.IOException {
        KeyStore ks = KeyStore.getInstance(STORE);
        ks.load(null);
        SecretKey k = (SecretKey) ks.getKey(ALIAS, null);
        if (k != null) return k;
        KeyGenerator g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
        g.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
        return g.generateKey();
    }

    synchronized boolean save(String key) {
        if (key.isEmpty()) return prefs.edit().clear().commit();
        try {
            Cipher c = Cipher.getInstance(MODE);
            c.init(Cipher.ENCRYPT_MODE, secret());
            byte[] data = c.doFinal(key.getBytes(StandardCharsets.UTF_8));
            return prefs.edit().putString("iv", Base64.encodeToString(c.getIV(), Base64.NO_WRAP))
                    .putString("data", Base64.encodeToString(data, Base64.NO_WRAP)).commit();
        } catch (Exception e) {
            Log.e("GALN", "could not save the key", e);
            return false;
        }
    }

    synchronized String load() {
        String iv = prefs.getString("iv", null), data = prefs.getString("data", null);
        if (iv == null || data == null) return "";
        try {
            Cipher c = Cipher.getInstance(MODE);
            c.init(Cipher.DECRYPT_MODE, secret(), new GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)));
            return new String(c.doFinal(Base64.decode(data, Base64.NO_WRAP)), StandardCharsets.UTF_8);
        } catch (Exception e) {
            Log.e("GALN", "could not read the key, asking for it again", e);
            return "";
        }
    }
}

package dev.ripidx.linuxserver;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.ActivityNotFoundException;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.text.InputType;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.net.URLDecoder;
import javax.net.ssl.HttpsURLConnection;

public final class MainActivity extends Activity {
    private static final int UPLOAD = 1;
    private static final int DOWNLOAD = 2;
    private static final long DOWNLOAD_LIMIT = 40L * 1024 * 1024;
    private WebView web;
    private TextView title;
    private URI server;
    private URI pendingDownload;
    private ValueCallback<Uri[]> fileChooser;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setBackgroundColor(Color.WHITE);

        LinearLayout toolbar = new LinearLayout(this);
        toolbar.setGravity(android.view.Gravity.CENTER_VERTICAL);
        toolbar.setPadding(dp(12), dp(4), dp(8), dp(4));
        toolbar.setBackgroundColor(0xff14263f);
        title = new TextView(this);
        title.setText("Linux Server");
        title.setTextColor(Color.WHITE);
        title.setTextSize(16);
        title.setSingleLine(true);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, dp(44), 1));
        title.setGravity(android.view.Gravity.CENTER_VERTICAL);
        Button connect = new Button(this);
        connect.setText("Server");
        connect.setOnClickListener(view -> showConnect(server == null ? "" : server.toString()));
        toolbar.addView(connect);
        layout.addView(toolbar);

        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setMixedContentMode(android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (!request.isForMainFrame()) return false;
                URI destination = parseHttps(request.getUrl().toString());
                if (destination == null) return true;
                if (sameOrigin(destination)) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, request.getUrl()));
                } catch (ActivityNotFoundException error) {
                    message("No browser is available.");
                }
                return true;
            }
            @Override public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                handler.cancel();
                message("Server certificate could not be verified. Install its CA, then reconnect.");
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                        FileChooserParams params) {
                if (fileChooser != null) fileChooser.onReceiveValue(null);
                fileChooser = callback;
                try {
                    startActivityForResult(params.createIntent(), UPLOAD);
                } catch (ActivityNotFoundException error) {
                    fileChooser.onReceiveValue(null);
                    fileChooser = null;
                    message("File picker unavailable.");
                }
                return true;
            }
        });
        web.setDownloadListener((url, agent, disposition, mime, length) -> startDownload(url, disposition));
        layout.addView(web, new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(layout);

        String supplied = pairingAddress(getIntent());
        String previous = getPreferences(MODE_PRIVATE).getString("server", "");
        if (supplied != null) showConnect(supplied);
        else if (!connect(previous)) showConnect("");
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String address = pairingAddress(intent);
        if (address != null) showConnect(address);
    }

    private String pairingAddress(Intent intent) {
        Uri data = intent.getData();
        return data != null && "linuxserver".equals(data.getScheme()) && "connect".equals(data.getHost())
            ? data.getQueryParameter("url") : null;
    }

    private void showConnect(String address) {
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint("https://192.168.1.40:8443");
        input.setText(address);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Connect to your server")
            .setMessage("Use the HTTPS address from the laptop. The server CA must be trusted on this phone.")
            .setView(input).setNegativeButton("Cancel", null).setPositiveButton("Connect", null).create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            .setOnClickListener(view -> {
                if (connect(input.getText().toString().trim())) dialog.dismiss();
                else input.setError("Enter an HTTPS server address without credentials.");
            }));
        dialog.show();
    }

    private boolean connect(String address) {
        URI target = parseHttps(address);
        if (target == null || target.getRawQuery() != null || target.getRawFragment() != null) return false;
        if (target.getPath() != null && !target.getPath().isEmpty() && !"/".equals(target.getPath())) return false;
        server = URI.create("https://" + target.getRawAuthority() + "/");
        getPreferences(MODE_PRIVATE).edit().putString("server", server.toString()).apply();
        title.setText(server.getRawAuthority());
        web.loadUrl(server.toString());
        return true;
    }

    private static URI parseHttps(String address) {
        try {
            URI uri = URI.create(address);
            if ("https".equalsIgnoreCase(uri.getScheme()) && uri.getHost() != null
                && uri.getUserInfo() == null && uri.getPort() <= 65535 && uri.getPort() != 0) return uri;
        } catch (IllegalArgumentException ignored) {
            // The address field shows the validation error.
        }
        return null;
    }

    private boolean sameOrigin(URI other) {
        if (server == null || other == null || !server.getHost().equalsIgnoreCase(other.getHost())) return false;
        int port = other.getPort() == -1 ? 443 : other.getPort();
        return port == (server.getPort() == -1 ? 443 : server.getPort());
    }

    private void startDownload(String url, String disposition) {
        URI source = parseHttps(url);
        if (!sameOrigin(source) || !source.getPath().matches("/api/files/download/[a-f0-9]{32}")) {
            message("Use a browser for downloads outside the server file library.");
            return;
        }
        String filename = "linux-server-file";
        if (disposition != null && disposition.contains("filename*=UTF-8''")) {
            try {
                filename = URLDecoder.decode(disposition.split("filename\\*=UTF-8''", 2)[1], "UTF-8");
            } catch (Exception ignored) { }
        }
        pendingDownload = source;
        Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        save.addCategory(Intent.CATEGORY_OPENABLE);
        save.setType("application/octet-stream");
        save.putExtra(Intent.EXTRA_TITLE, filename);
        try {
            startActivityForResult(save, DOWNLOAD);
        } catch (ActivityNotFoundException error) {
            pendingDownload = null;
            message("File picker unavailable.");
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == UPLOAD && fileChooser != null) {
            fileChooser.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            fileChooser = null;
        }
        if (request == DOWNLOAD) {
            URI source = pendingDownload;
            pendingDownload = null;
            if (result == RESULT_OK && data != null && data.getData() != null && sameOrigin(source)) {
                Uri target = data.getData();
                String cookie = CookieManager.getInstance().getCookie(source.toString());
                new Thread(() -> download(source, target, cookie)).start();
            }
        }
    }

    private void download(URI source, Uri target, String cookie) {
        HttpsURLConnection connection = null;
        try {
            connection = (HttpsURLConnection) source.toURL().openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(5000);
            connection.setReadTimeout(8000);
            if (cookie != null) connection.setRequestProperty("Cookie", cookie);
            if (connection.getResponseCode() != 200 || connection.getContentLengthLong() > DOWNLOAD_LIMIT) {
                throw new java.io.IOException("Invalid download response");
            }
            try (InputStream input = connection.getInputStream();
                 OutputStream output = getContentResolver().openOutputStream(target)) {
                if (output == null) throw new java.io.IOException("File unavailable");
                byte[] buffer = new byte[16384];
                long total = 0;
                int count;
                while ((count = input.read(buffer)) != -1) {
                    total += count;
                    if (total > DOWNLOAD_LIMIT) throw new java.io.IOException("File too large");
                    output.write(buffer, 0, count);
                }
                if (connection.getContentLengthLong() >= 0 && total != connection.getContentLengthLong()) {
                    throw new java.io.IOException("Incomplete download");
                }
            }
            runOnUiThread(() -> message("File saved."));
        } catch (Exception error) {
            runOnUiThread(() -> message("Download failed. Sign in again and retry."));
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void message(String text) {
        Toast.makeText(this, text, Toast.LENGTH_LONG).show();
    }
}

package network.privateness.nesssuite;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.net.http.SslError;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import androidx.webkit.JavaScriptReplyProxy;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * NESS SUITE Android shell, M3.
 *
 * Security boundary:
 * - HTTPS origin is build-time pinned; no wildcard origin rules.
 * - The message bridge accepts main-frame messages from that origin only.
 * - Voice/media bridge calls are accepted only while /voip is active; the two
 *   Suite notification-preference methods are separately allowlisted on first-party product routes.
 * - No legacy addJavascriptInterface bridge is used.
 * - The device identity key is created only on explicit pairing and remains in Android Keystore.
 * - Native alert starts are accepted only from provider-delivered, bounded push invitations; page code cannot fabricate an incoming call.
 * - Notification actions only reopen the trusted Voice route; the server remains the authority for answer, decline and billing.
 */
public final class MainActivity extends Activity {
    private static volatile MainActivity activeInstance;
    private static final int REQUEST_MICROPHONE = 7201;
    private static final int REQUEST_FILE_PICKER = 7202;
    private static final int REQUEST_NOTIFICATIONS = 7203;
    private static final int REQUEST_CAMERA = 7204;
    private static final String PAIR_PREFS = "ness_native_pairing_v1";
    private static final int MAX_NATIVE_MESSAGE_CHARS = 8192;
    private static final int MAX_CALLS_PER_MINUTE = 120;
    private static final Pattern REQUEST_ID_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{16,80}$");
    private static final Pattern CALL_ID_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{20,80}$");
    private static final Pattern CONFERENCE_ID_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{20,64}$");
    private static final Pattern EVENT_ID_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{16,96}$");
    private static final Pattern ALERT_TOKEN_PATTERN = Pattern.compile("^[A-Za-z0-9._~-]{16,2048}$");

    private final ArrayDeque<Long> requestTimes = new ArrayDeque<>();
    private final Set<String> recentRequestIds = new HashSet<>();
    private final List<PermissionRequest> pendingAudioRequests = new ArrayList<>();
    private final List<PermissionRequest> pendingCameraRequests = new ArrayList<>();

    private Uri trustedOrigin;
    private WebView webView;
    private FrameLayout root;
    private ProgressBar progress;
    private TextView errorView;
    private ValueCallback<Uri[]> pendingFileChooser;
    private boolean microphonePromptInFlight;
    private boolean cameraPromptInFlight;
    private boolean bridgeReady;
    private boolean activityResumed;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        activeInstance = this;
        applyIncomingCallWindowPolicy(getIntent());
        trustedOrigin = Uri.parse(BuildConfig.NESS_SERVER_ORIGIN);
        configureSystemBars();
        createContainer();

        if (trustedOrigin.getScheme() == null || !"https".equals(trustedOrigin.getScheme()) ||
            trustedOrigin.getHost() == null || trustedOrigin.getUserInfo() != null ||
            trustedOrigin.getPath() == null || !trustedOrigin.getPath().isEmpty() && !"/".equals(trustedOrigin.getPath()) ||
            trustedOrigin.getQuery() != null || trustedOrigin.getFragment() != null) {
            showFatal("NESS SUITE cannot start because its trusted server origin is invalid.");
            return;
        }

        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            showFatal("This Android System WebView is too old to establish NESS SUITE's secure native channel. Update Android System WebView and try again.");
            return;
        }
        createWebView();
        installOriginBoundNativeBridge();
        NativeCallAlertService.ensureChannel(this);
        openInitialRoute(getIntent());
        if (getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).contains("device_id")) {
            NativePushRegistrar.schedule(this);
            getWindow().getDecorView().postDelayed(() -> NativeSuiteNotificationRegistrar.showConsentIfNeeded(this), 1100L);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        applyIncomingCallWindowPolicy(intent);
        if (webView != null) openInitialRoute(intent);
    }

    private void applyIncomingCallWindowPolicy(Intent intent) {
        String action = intent == null ? null : intent.getStringExtra("native_action");
        String callId = intent == null ? null : intent.getStringExtra("call_id");
        String eventId = intent == null ? null : intent.getStringExtra("event_id");
        long expiresAt = intent == null ? 0L : intent.getLongExtra("expires_at", 0L);
        boolean validIncoming = "open".equals(action) &&
            CALL_ID_PATTERN.matcher(callId == null ? "" : callId).matches() &&
            EVENT_ID_PATTERN.matcher(eventId == null ? "" : eventId).matches() &&
            expiresAt > System.currentTimeMillis() / 1000L &&
            expiresAt <= System.currentTimeMillis() / 1000L + 90L &&
            NativeCallAlertService.consumeFullScreenWakeIntent(this, intent);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(validIncoming);
            setTurnScreenOn(validIncoming);
        } else {
            Window window = getWindow();
            if (validIncoming) {
                window.addFlags(android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED |
                    android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
            } else {
                window.clearFlags(android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED |
                    android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
            }
        }
        if (validIncoming) {
            getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else {
            getWindow().clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
    }

    private void openInitialRoute(Intent intent) {
        if (webView == null) return;
        String suiteRoute = intent == null ? null : intent.getStringExtra("suite_notification_route");
        if (suiteRoute != null) {
            // Route is an exact local allowlist. Never accept arbitrary notification URLs.
            if (java.util.Arrays.asList("/", "/burn", "/invoice", "/ssh-access", "/storage", "/wormhole").contains(suiteRoute)) {
                String service = intent.getStringExtra("suite_notification_service");
                String suiteEventId = intent.getStringExtra("suite_notification_event_id");
                long suiteExpiresAt = intent.getLongExtra("suite_notification_expires_at", 0L);
                SuiteNotificationContract.Entry serviceEntry = SuiteNotificationContract.serviceEntry(service);
                if (serviceEntry != null && suiteRoute.equals(serviceEntry.route) &&
                    suiteEventId != null && SuiteNotificationContract.EVENT_ID.matcher(suiteEventId).matches()) {
                    NativeSuiteNotificationRegistrar.acknowledge(this, service, suiteEventId, suiteExpiresAt, "opened");
                }
                webView.loadUrl(BuildConfig.NESS_SERVER_ORIGIN + suiteRoute);
                return;
            }
        }
        String action = intent == null ? null : intent.getStringExtra("native_action");
        String callId = intent == null ? null : intent.getStringExtra("call_id");
        String eventId = intent == null ? null : intent.getStringExtra("event_id");
        long expiresAt = intent == null ? 0L : intent.getLongExtra("expires_at", 0L);
        if (("answer".equals(action) || "decline".equals(action) || "end".equals(action) || "open".equals(action)) &&
            CALL_ID_PATTERN.matcher(callId == null ? "" : callId).matches() &&
            EVENT_ID_PATTERN.matcher(eventId == null ? "" : eventId).matches() &&
            expiresAt >= System.currentTimeMillis() / 1000L) {
            Uri.Builder route = trustedOrigin.buildUpon().appendPath("voip")
                .appendQueryParameter("native_action", action)
                .appendQueryParameter("native_call_id", callId)
                .appendQueryParameter("native_event_id", eventId)
                .appendQueryParameter("native_expires_at", Long.toString(expiresAt));
            webView.loadUrl(route.build().toString());
        } else {
            webView.loadUrl(BuildConfig.NESS_SERVER_ORIGIN + "/suite");
        }
    }

    private void configureSystemBars() {
        Window window = getWindow();
        window.setStatusBarColor(Color.rgb(8, 11, 16));
        window.setNavigationBarColor(Color.rgb(8, 11, 16));
        window.getDecorView().setSystemUiVisibility(0);
    }

    private void createContainer() {
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(8, 11, 16));
        root.setFocusableInTouchMode(true);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            int left = insets.getSystemWindowInsetLeft();
            int top = insets.getSystemWindowInsetTop();
            int right = insets.getSystemWindowInsetRight();
            int bottom = insets.getSystemWindowInsetBottom();
            view.setPadding(left, top, right, bottom);
            return insets;
        });

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setIndeterminate(true);
        FrameLayout.LayoutParams progressParams = new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(3), Gravity.TOP
        );
        root.addView(progress, progressParams);

        errorView = new TextView(this);
        errorView.setTextColor(Color.WHITE);
        errorView.setTextSize(16);
        errorView.setGravity(Gravity.CENTER);
        errorView.setPadding(dp(28), dp(28), dp(28), dp(28));
        errorView.setVisibility(View.GONE);
        errorView.setOnClickListener(view -> reloadTrustedEntry());
        root.addView(errorView, new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ));
        setContentView(root);
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void createWebView() {
        webView = new WebView(this);
        webView.setBackgroundColor(Color.rgb(8, 11, 16));
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            settings.setSafeBrowsingEnabled(true);
        }
        webView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, false);

        FrameLayout.LayoutParams webParams = new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        );
        root.addView(webView, 0, webParams);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                if (isTrustedOrigin(url)) return false;
                if (request.isForMainFrame() && request.hasGesture()) openExternalOrSystemUri(url);
                // Untrusted subframes are always blocked.
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                progress.setVisibility(View.VISIBLE);
                errorView.setVisibility(View.GONE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                progress.setVisibility(View.GONE);
                if (!isTrustedOrigin(Uri.parse(url))) {
                    view.stopLoading();
                    showFatal("NESS SUITE blocked an unexpected navigation.");
                }
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                // Never offer a certificate-error bypass inside the privileged application.
                handler.cancel();
                if (error != null && isTrustedOrigin(Uri.parse(error.getUrl()))) {
                    showFatal("A secure connection to NESS SUITE could not be verified. Check the server certificate and network.");
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request.isForMainFrame()) {
                    showFatal("NESS SUITE is temporarily unreachable. Check your connection, then tap here to retry.");
                }
            }

            @Override
            public boolean onRenderProcessGone(WebView view, android.webkit.RenderProcessGoneDetail detail) {
                if (pendingFileChooser != null) {
                    pendingFileChooser.onReceiveValue(null);
                    pendingFileChooser = null;
                }
                view.destroy();
                if (root != null) root.removeView(view);
                webView = null;
                bridgeReady = false;
                showFatal("NESS SUITE's secure rendering process stopped unexpectedly. Tap here to restart the application.");
                return true;
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                runOnUiThread(() -> handleWebPermissionRequest(request));
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                pendingAudioRequests.remove(request);
                pendingCameraRequests.remove(request);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (pendingFileChooser != null) pendingFileChooser.onReceiveValue(null);
                pendingFileChooser = callback;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try {
                    startActivityForResult(intent, REQUEST_FILE_PICKER);
                    return true;
                } catch (RuntimeException error) {
                    pendingFileChooser = null;
                    callback.onReceiveValue(null);
                    return false;
                }
            }
        });
    }

    private void installOriginBoundNativeBridge() {
        if (webView == null || bridgeReady) return;
        Set<String> allowedOrigins = Collections.singleton(trustedOrigin.toString());
        try {
            WebViewCompat.addWebMessageListener(webView, "NessSuiteNativeHost", allowedOrigins,
                (view, message, sourceOrigin, isMainFrame, replyProxy) -> {
                    if (!isMainFrame || !isTrustedOrigin(sourceOrigin) || !isTrustedNativeBridgePage(view.getUrl())) {
                        replyProxy.postMessage(failureEnvelope(null, "native_bridge_forbidden_context").toString());
                        return;
                    }
                    String raw = message.getType() == WebMessageCompat.TYPE_STRING ? message.getData() : null;
                    JSONObject response = dispatchNativeRequest(raw, view.getUrl());
                    replyProxy.postMessage(response.toString());
                }
            );
            bridgeReady = true;
        } catch (RuntimeException error) {
            bridgeReady = false;
            showFatal("NESS SUITE could not establish its origin-restricted native channel. Update Android System WebView and retry.");
        }
    }

    private JSONObject dispatchNativeRequest(String raw, String pageUrl) {
        String requestId = null;
        if (raw == null || raw.length() == 0 || raw.length() > MAX_NATIVE_MESSAGE_CHARS) {
            return failureEnvelope(null, "invalid_native_request");
        }
        if (!consumeRequestBudget()) return failureEnvelope(null, "native_request_rate_limited");

        try {
            JSONObject request = new JSONObject(raw);
            if (!hasOnlyKeys(request, "protocolVersion", "requestId", "method", "payload")) {
                return failureEnvelope(null, "invalid_native_request_envelope");
            }
            Object versionValue = request.opt("protocolVersion");
            Object methodValue = request.opt("method");
            requestId = request.optString("requestId", null);
            if (!(versionValue instanceof Integer) || ((Integer) versionValue).intValue() != 1 ||
                !(methodValue instanceof String) || requestId == null ||
                !REQUEST_ID_PATTERN.matcher(requestId).matches()) {
                return failureEnvelope(requestId, "invalid_native_request_envelope");
            }
            if (!recentRequestIds.add(requestId)) {
                return failureEnvelope(requestId, "native_request_replayed");
            }
            if (recentRequestIds.size() > 256) {
                Iterator<String> iterator = recentRequestIds.iterator();
                if (iterator.hasNext()) {
                    iterator.next();
                    iterator.remove();
                }
            }

            String method = (String) methodValue;
            boolean suiteNotificationMethod = "getNativeSuiteNotificationPreferences".equals(method) ||
                "setNativeSuiteNotificationPreferences".equals(method);
            // Device settings may use only the two narrowly-scoped notification-preference
            // methods on first-party Suite pages. Every existing privileged Voice method
            // remains restricted to /voip; widening the transport does not widen authority.
            if (suiteNotificationMethod ? !isTrustedSuiteProductPage(pageUrl) : !isTrustedVoicePage(pageUrl)) {
                return failureEnvelope(requestId, "native_method_forbidden_context");
            }
            JSONObject payload = request.optJSONObject("payload");
            if (payload == null) return failureEnvelope(requestId, "invalid_native_payload");
            JSONObject result;
            switch (method) {
                case "getNativeSuiteNotificationPreferences":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = NativeSuiteNotificationRegistrar.preferenceStatus(this);
                    break;
                case "setNativeSuiteNotificationPreferences":
                    if (!hasOnlyKeys(payload, "services") || !(payload.opt("services") instanceof org.json.JSONArray))
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = NativeSuiteNotificationRegistrar.savePreferences(this, payload.getJSONArray("services"));
                    break;
                case "getRuntimeInfo":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = runtimeInfo();
                    break;
                case "getDeviceIdentity":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = NativeDeviceIdentity.getExistingIdentity(this);
                    break;
                case "createDeviceIdentity":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = NativeDeviceIdentity.getIdentity(this);
                    break;
                case "signPairingChallenge":
                    if (!hasOnlyKeys(payload, "walletId", "deviceId", "challengeId", "challenge", "expiresAt"))
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = NativeDeviceIdentity.signPairingChallenge(this, payload);
                    break;
                case "markDevicePaired":
                    if (!hasOnlyKeys(payload, "walletId", "deviceId")) return failureEnvelope(requestId, "invalid_native_payload");
                    result = markDevicePaired(payload);
                    break;
                case "clearDevicePairing":
                    if (!hasOnlyKeys(payload, "deviceId")) return failureEnvelope(requestId, "invalid_native_payload");
                    result = clearDevicePairing(payload);
                    break;
                case "requestCallAlertPermissions":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = requestCallAlertPermissions();
                    break;
                case "getCallAlertDiagnostics":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = getCallAlertDiagnostics();
                    break;
                case "openBackgroundCallSettings":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = openBackgroundCallSettings();
                    break;
                case "openCallNotificationSettings":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = openCallNotificationSettings();
                    break;
                case "registerCallAlertTransport":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = registerCallAlertTransport();
                    break;
                case "completeCallKitAction":
                    if (!hasOnlyKeys(payload, "callId", "action", "success")) return failureEnvelope(requestId, "invalid_native_payload");
                    result = operationFailure("callkit_not_available_on_android");
                    break;
                case "startIncomingCallAlert":
                    if (!isValidStartAlertPayload(payload)) return failureEnvelope(requestId, "invalid_native_payload");
                    result = operationFailure("push_invitation_required");
                    break;
                case "stopIncomingCallAlert":
                    if (!isValidStopAlertPayload(payload)) return failureEnvelope(requestId, "invalid_native_payload");
                    NativeCallAlertService.stopPayloadFromBridge(this, payload.optString("callId"));
                    result = new JSONObject().put("stopped", true);
                    break;
                case "prepareCallMediaSession":
                    if (!hasOnlyKeys(payload, "callId") || !CALL_ID_PATTERN.matcher(payload.optString("callId", "")).matches())
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = new JSONObject().put("success", true).put("state", "deferred_until_microphone_capture");
                    break;
                case "startCallMediaSession":
                    if (!hasOnlyKeys(payload, "callId") || !CALL_ID_PATTERN.matcher(payload.optString("callId", "")).matches())
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = startCallMediaSession(payload.optString("callId"));
                    break;
                case "renewCallMediaSession":
                    if (!hasOnlyKeys(payload, "callId") || !CALL_ID_PATTERN.matcher(payload.optString("callId", "")).matches())
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = renewCallMediaSession(payload.optString("callId"));
                    break;
                case "stopCallMediaSession":
                    if (!hasOnlyKeys(payload, "callId", "reason") || !CALL_ID_PATTERN.matcher(payload.optString("callId", "")).matches() ||
                        !isValidMediaStopReason(payload.optString("reason", "")))
                        return failureEnvelope(requestId, "invalid_native_payload");
                    NativeCallMediaSessionService.stop(this, payload.optString("callId"));
                    result = new JSONObject().put("success", true).put("state", "stop_requested");
                    break;
                case "getCallMediaDiagnostics":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = new JSONObject().put("success", true).put("diagnostics", new JSONObject()
                        .put("state", NativeCallMediaSessionService.diagnosticsState())
                        .put("route", "unknown").put("interruption", false));
                    break;
                case "startConferenceMediaSession":
                    if (!hasOnlyKeys(payload, "conferenceId") ||
                        !CONFERENCE_ID_PATTERN.matcher(payload.optString("conferenceId", "")).matches())
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = startConferenceMediaSession(payload.optString("conferenceId"));
                    break;
                case "renewConferenceMediaSession":
                    if (!hasOnlyKeys(payload, "conferenceId") ||
                        !CONFERENCE_ID_PATTERN.matcher(payload.optString("conferenceId", "")).matches())
                        return failureEnvelope(requestId, "invalid_native_payload");
                    result = renewConferenceMediaSession(payload.optString("conferenceId"));
                    break;
                case "stopConferenceMediaSession":
                    if (!hasOnlyKeys(payload, "conferenceId", "reason") ||
                        !CONFERENCE_ID_PATTERN.matcher(payload.optString("conferenceId", "")).matches() ||
                        !isValidConferenceMediaStopReason(payload.optString("reason", "")))
                        return failureEnvelope(requestId, "invalid_native_payload");
                    NativeConferenceMediaSessionService.stop(this, payload.optString("conferenceId"));
                    result = new JSONObject().put("success", true).put("state", "stop_requested");
                    break;
                case "getConferenceMediaDiagnostics":
                    if (payload.length() != 0) return failureEnvelope(requestId, "invalid_native_payload");
                    result = new JSONObject().put("success", true).put("state",
                        NativeConferenceMediaSessionService.diagnosticsState());
                    break;
                default:
                    return failureEnvelope(requestId, "native_method_not_allowed");
            }

            JSONObject response = new JSONObject();
            response.put("protocolVersion", 1);
            response.put("requestId", requestId);
            response.put("success", true);
            response.put("result", result);
            return response;
        } catch (JSONException error) {
            return failureEnvelope(requestId, "invalid_native_request_json");
        } catch (RuntimeException error) {
            // Do not serialize exception messages, native paths or implementation details to the page.
            return failureEnvelope(requestId, "native_operation_failed");
        } catch (Exception error) {
            // Keystore/provider APIs expose checked failures. Keep their details
            // native-only and fail closed rather than leaking implementation state.
            return failureEnvelope(requestId, "native_operation_failed");
        }
    }


    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        boolean granted = grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (requestCode == REQUEST_NOTIFICATIONS) {
            if (granted) {
                NativeCallAlertService.ensureChannel(this);
                NativePushRegistrar.schedule(this);
                NativeSuiteNotificationRegistrar.schedule(this);
            }
            return;
        }
        if (requestCode == NativeSuiteNotificationRegistrar.REQUEST_POST_NOTIFICATIONS) {
            NativeSuiteNotificationRegistrar.onPermissionResult(this, granted);
            return;
        }
        if (requestCode == REQUEST_MICROPHONE) {
            microphonePromptInFlight = false;
            List<PermissionRequest> requests = new ArrayList<>(pendingAudioRequests);
            pendingAudioRequests.clear();
            for (PermissionRequest request : requests) {
                if (granted && checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED &&
                    webView != null && isTrustedVoicePage(webView.getUrl()) &&
                    isTrustedOrigin(Uri.parse(request.getOrigin().toString()))) {
                    request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else {
                    request.deny();
                }
            }
            return;
        }
        if (requestCode == REQUEST_CAMERA) {
            cameraPromptInFlight = false;
            List<PermissionRequest> requests = new ArrayList<>(pendingCameraRequests);
            pendingCameraRequests.clear();
            for (PermissionRequest request : requests) {
                if (granted && checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED &&
                    webView != null && isTrustedVoicePage(webView.getUrl()) &&
                    isTrustedOrigin(Uri.parse(request.getOrigin().toString()))) {
                    request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                } else {
                    request.deny();
                }
            }
        }
    }

    private boolean hasOnlyKeys(JSONObject payload, String... expected) {
        if (payload == null || payload.length() != expected.length) return false;
        for (String key : expected) if (!payload.has(key)) return false;
        return true;
    }

    private boolean isValidStartAlertPayload(JSONObject payload) {
        if (!hasOnlyKeys(payload, "callId", "eventId", "expiresAt", "opaqueAlertToken")) return false;
        String callId = payload.optString("callId", "");
        String eventId = payload.optString("eventId", "");
        String token = payload.optString("opaqueAlertToken", "");
        Object expiryValue = payload.opt("expiresAt");
        if (!(expiryValue instanceof Number)) return false;
        long expiry = ((Number) expiryValue).longValue();
        long now = System.currentTimeMillis();
        return CALL_ID_PATTERN.matcher(callId).matches() && EVENT_ID_PATTERN.matcher(eventId).matches() &&
            ALERT_TOKEN_PATTERN.matcher(token).matches() && expiry > now && expiry <= now + 90_000L &&
            ((Number) expiryValue).doubleValue() == (double) expiry;
    }

    private boolean isValidStopAlertPayload(JSONObject payload) {
        if (payload == null || !(payload.length() == 2 || payload.length() == 3) ||
            !payload.has("callId") || !payload.has("reason")) return false;
        for (Iterator<String> keys = payload.keys(); keys.hasNext();) {
            String key = keys.next();
            if (!"callId".equals(key) && !"eventId".equals(key) && !"reason".equals(key)) return false;
        }
        String callId = payload.optString("callId", "");
        String reason = payload.optString("reason", "");
        if (!CALL_ID_PATTERN.matcher(callId).matches() || !isValidStopReason(reason)) return false;
        if (!payload.has("eventId") || payload.isNull("eventId")) return true;
        return EVENT_ID_PATTERN.matcher(payload.optString("eventId", "")).matches();
    }

    private boolean isValidStopReason(String reason) {
        return "answered".equals(reason) || "rejected".equals(reason) || "cancelled".equals(reason) ||
            "expired".equals(reason) || "ended".equals(reason) || "revoked".equals(reason) ||
            "user_dismissed".equals(reason) || "superseded".equals(reason) || "unknown".equals(reason);
    }

    private JSONObject markDevicePaired(JSONObject payload) throws Exception {
        String walletId = payload.optString("walletId", "");
        String deviceId = payload.optString("deviceId", "");
        if (!walletId.matches("^nv_[A-Za-z0-9_-]{27}$") || !deviceId.matches("^nd_[A-Za-z0-9_-]{27}$"))
            return operationFailure("invalid_pairing_identity");
        JSONObject identity = NativeDeviceIdentity.getExistingIdentity(this);
        if (!deviceId.equals(identity.optString("device_id"))) return operationFailure("device_identity_mismatch");
        getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).edit()
            .putString("wallet_id", walletId).putString("device_id", deviceId).apply();
        NativePushRegistrar.schedule(this);
        getWindow().getDecorView().postDelayed(() -> NativeSuiteNotificationRegistrar.showConsentIfNeeded(this), 700L);
        JSONObject result = new JSONObject();
        result.put("paired", true);
        result.put("registrationState", NativePushRegistrar.registrationState(this));
        return result;
    }

    private JSONObject clearDevicePairing(JSONObject payload) throws JSONException {
        String deviceId = payload.optString("deviceId", "");
        String stored = getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).getString("device_id", "");
        if (!deviceId.equals(stored)) return operationFailure("paired_device_mismatch");

        // Snapshot the native Suite registration identity before pair metadata is erased.
        // Never discard a failed revocation: the durable job will retry with the cached
        // device id and Keystore key even after the local pairing state is cleared.
        boolean suiteRevocationPending = NativeSuiteNotificationRegistrar.prepareRevocation(this);
        if (!getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).edit().clear().commit())
            throw new IllegalStateException("native_pairing_clear_failed");
        if (!getSharedPreferences("ness_native_push_v1", MODE_PRIVATE).edit().clear().commit())
            throw new IllegalStateException("native_voice_push_state_clear_failed");
        if (suiteRevocationPending) NativePushRegistrationJob.schedule(this);

        JSONObject result = new JSONObject();
        result.put("paired", false);
        result.put("suiteRevocationPending", suiteRevocationPending);
        return result;
    }

    private JSONObject requestCallAlertPermissions() throws Exception {
        NativeCallAlertService.ensureChannel(this);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_NOTIFICATIONS);
            JSONObject result = new JSONObject();
            result.put("success", false);
            result.put("reason", "notification_permission_prompt_requested");
            result.put("permissionState", "prompting");
            return result;
        }
        if (!NativeCallAlertService.notificationsEnabled(this)) {
            Intent settings = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            try { startActivity(settings); } catch (RuntimeException ignored) { }
            JSONObject result = operationFailure("notification_permission_disabled_in_settings");
            result.put("settingsActionOpened", true);
            return result;
        }
        NativePushRegistrar.schedule(this);
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("permissionState", "granted");
        result.put("fullScreenIntentAllowed", NativeCallAlertService.canUseFullScreenIntent(this));
        return result;
    }

    private JSONObject registerCallAlertTransport() throws JSONException {
        String deviceId = getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).getString("device_id", "");
        String walletId = getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).getString("wallet_id", "");
        if (deviceId.isEmpty() || walletId.isEmpty()) return operationFailure("native_device_not_paired");
        if (!NativePushRegistrar.isFirebaseConfigured(this)) return operationFailure("firebase_android_configuration_missing");
        if (!NativeCallAlertService.notificationsEnabled(this)) return operationFailure("notification_permission_required");
        NativePushRegistrar.schedule(this);
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("registrationState", NativePushRegistrar.registrationState(this));
        return result;
    }

    private JSONObject getCallAlertDiagnostics() throws JSONException {
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("platform", "android");
        result.put("notificationPermission", NativeCallAlertService.notificationsEnabled(this));
        result.put("notificationChannelImportance", NativeCallAlertService.channelImportance(this));
        result.put("notificationChannelSoundEnabled", NativeCallAlertService.channelSoundEnabled(this));
        result.put("notificationChannelVibrationEnabled", NativeCallAlertService.channelVibrationEnabled(this));
        result.put("fullScreenIntentAllowed", NativeCallAlertService.canUseFullScreenIntent(this));
        result.put("firebaseConfigured", NativePushRegistrar.isFirebaseConfigured(this));
        result.put("pushRegistrationState", NativePushRegistrar.registrationState(this));
        result.put("ringtonePlayerActive", NativeCallAlertService.isPlayerActive());
        result.put("paired", getSharedPreferences(PAIR_PREFS, MODE_PRIVATE).contains("device_id"));
        PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        result.put("batteryOptimizationExempt", Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            power != null && power.isIgnoringBatteryOptimizations(getPackageName()));
        result.put("powerSaveMode", power != null && power.isPowerSaveMode());
        result.put("deviceIdleMode", Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && power != null && power.isDeviceIdleMode());
        android.media.AudioManager audioManager = (android.media.AudioManager) getSystemService(AUDIO_SERVICE);
        result.put("ringerMode", audioManager == null ? -1 : audioManager.getRingerMode());
        return result;
    }

    private JSONObject openBackgroundCallSettings() throws JSONException {
        try {
            Intent intent = new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
            JSONObject result = new JSONObject();
            result.put("success", true);
            result.put("settingsOpened", true);
            return result;
        } catch (RuntimeException unavailable) {
            return operationFailure("battery_settings_unavailable");
        }
    }

    private JSONObject openCallNotificationSettings() throws JSONException {
        try {
            Intent intent;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                intent = new Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName())
                    .putExtra(Settings.EXTRA_CHANNEL_ID, NativeCallAlertService.CHANNEL_ID);
            } else {
                intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName()));
            }
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
            return new JSONObject().put("success", true).put("settingsOpened", true);
        } catch (RuntimeException unavailable) {
            return operationFailure("call_notification_settings_unavailable");
        }
    }

    private JSONObject runtimeInfo() throws JSONException {
        PackageInfo packageInfo;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                packageInfo = getPackageManager().getPackageInfo(
                    getPackageName(), PackageManager.PackageInfoFlags.of(0)
                );
            } else {
                //noinspection deprecation
                packageInfo = getPackageManager().getPackageInfo(getPackageName(), 0);
            }
        } catch (PackageManager.NameNotFoundException error) {
            throw new IllegalStateException("package_metadata_unavailable");
        }

        JSONObject capabilities = new JSONObject();
        capabilities.put("incomingCallAlerts", true);
        capabilities.put("nativePushRegistration", NativePushRegistrar.isFirebaseConfigured(this));
        capabilities.put("callAlertDiagnostics", true);
        capabilities.put("nativeDeviceIdentity", true);
        capabilities.put("nativeCallMediaLifecycle", true);
        capabilities.put("nativeConferenceMediaLifecycle", true);
        // Group media uses the same pinned LiveKit JS SDK as the PWA inside this
        // origin-locked WebView. This capability only describes its FGS lease;
        // it is not a claim that an external Android SDK or device is qualified.
        capabilities.put("liveKitWebViewMedia", true);
        capabilities.put("nativeWebRTCMedia", false);

        JSONObject result = new JSONObject();
        result.put("productId", "ness-suite");
        result.put("protocolVersion", 1);
        result.put("nativeShell", true);
        result.put("platform", "android");
        result.put("appId", getPackageName());
        result.put("appVersion", packageInfo.versionName == null ? "0.2.1" : packageInfo.versionName);
        result.put("capabilities", capabilities);
        return result;
    }

    private JSONObject startCallMediaSession(String callId) throws JSONException {
        if (!activityResumed) return operationFailure("activity_not_foreground");
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            return operationFailure("microphone_permission_not_granted");
        if (!NativeCallMediaSessionService.start(this, callId))
            return operationFailure("media_foreground_service_start_rejected");
        return new JSONObject().put("success", true).put("state", "start_requested");
    }

    private JSONObject renewCallMediaSession(String callId) throws JSONException {
        if (!NativeCallMediaSessionService.renew(this, callId))
            return operationFailure("media_session_not_active");
        return new JSONObject().put("success", true).put("state", "renewed");
    }

    private JSONObject startConferenceMediaSession(String conferenceId) throws JSONException {
        if (!activityResumed) return operationFailure("activity_not_foreground");
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            return operationFailure("microphone_permission_not_granted");
        if (!NativeConferenceMediaSessionService.start(this, conferenceId))
            return operationFailure("conference_media_foreground_service_start_rejected");
        return new JSONObject().put("success", true).put("state", "start_requested");
    }

    private JSONObject renewConferenceMediaSession(String conferenceId) throws JSONException {
        if (!NativeConferenceMediaSessionService.renew(this, conferenceId))
            return operationFailure("conference_media_session_not_active");
        return new JSONObject().put("success", true).put("state", "active");
    }

    private boolean isValidConferenceMediaStopReason(String reason) {
        return java.util.Arrays.asList("ended", "failed", "cancelled", "media_setup_failed",
            "user_ended", "lease_lost", "revoked", "unknown").contains(reason);
    }

    private boolean isValidMediaStopReason(String reason) {
        return java.util.Arrays.asList("ended", "failed", "cancelled", "media_setup_failed", "user_ended", "lease_lost", "unknown").contains(reason);
    }

    private JSONObject operationFailure(String reason) throws JSONException {
        JSONObject result = new JSONObject();
        result.put("success", false);
        result.put("reason", reason);
        return result;
    }

    private JSONObject failureEnvelope(String requestId, String reason) {
        JSONObject response = new JSONObject();
        try {
            response.put("protocolVersion", 1);
            if (requestId != null && REQUEST_ID_PATTERN.matcher(requestId).matches()) response.put("requestId", requestId);
            response.put("success", false);
            response.put("reason", reason);
        } catch (JSONException ignored) {
            // JSONObject.put with non-null primitive values should not fail.
        }
        return response;
    }

    private boolean consumeRequestBudget() {
        long now = SystemClock.elapsedRealtime();
        while (!requestTimes.isEmpty() && now - requestTimes.peekFirst() > 60_000L) requestTimes.removeFirst();
        if (requestTimes.size() >= MAX_CALLS_PER_MINUTE) return false;
        requestTimes.addLast(now);
        return true;
    }

    private boolean isTrustedOrigin(Uri candidate) {
        if (candidate == null || !"https".equals(candidate.getScheme()) || candidate.getHost() == null) return false;
        if (candidate.getUserInfo() != null) return false;
        int expectedPort = trustedOrigin.getPort() == -1 ? 443 : trustedOrigin.getPort();
        int actualPort = candidate.getPort() == -1 ? 443 : candidate.getPort();
        return trustedOrigin.getHost().equalsIgnoreCase(candidate.getHost()) && expectedPort == actualPort;
    }

    private boolean isTrustedVoicePage(String rawUrl) {
        if (rawUrl == null) return false;
        try {
            Uri url = Uri.parse(rawUrl);
            String path = url.getPath();
            return isTrustedOrigin(url) && ("/voip".equals(path) || "/voip/".equals(path)) &&
                url.getUserInfo() == null && url.getFragment() == null;
        } catch (RuntimeException error) {
            return false;
        }
    }

    /** First-party routes that render the shared Device settings control center. */
    private boolean isTrustedSuiteProductPage(String rawUrl) {
        if (rawUrl == null) return false;
        try {
            Uri url = Uri.parse(rawUrl);
            String path = url.getPath();
            if (!isTrustedOrigin(url) || path == null || url.getUserInfo() != null || url.getFragment() != null) return false;
            if (java.util.Arrays.asList("/", "/suite", "/burn", "/invoice", "/ssh-access", "/storage",
                "/wormhole", "/wormhole/dpo", "/wormhole/offline", "/console", "/voip").contains(path)) return true;
            // Detail views are same-origin first-party product routes with exactly one
            // opaque path segment. Do not authorize API paths, arbitrary prefixes or
            // decoded path traversal as a side effect of broad startsWith checks.
            return path.matches("^/burn/d/[A-Za-z0-9_-]{12,256}$") ||
                path.matches("^/invoice/i/[A-Za-z0-9_-]{12,256}$") ||
                path.matches("^/storage/o/[A-Za-z0-9_-]{12,256}$");
        } catch (RuntimeException error) {
            return false;
        }
    }

    private boolean isTrustedNativeBridgePage(String rawUrl) {
        return isTrustedVoicePage(rawUrl) || isTrustedSuiteProductPage(rawUrl);
    }

    private void handleWebPermissionRequest(PermissionRequest request) {
        if (!isTrustedOrigin(Uri.parse(request.getOrigin().toString())) || webView == null ||
            !isTrustedVoicePage(webView.getUrl())) {
            request.deny();
            return;
        }
        String[] requested = request.getResources();
        if (requested.length != 1) {
            request.deny();
            return;
        }
        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(requested[0])) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                return;
            }
            pendingAudioRequests.add(request);
            if (!microphonePromptInFlight) {
                microphonePromptInFlight = true;
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQUEST_MICROPHONE);
            }
            return;
        }
        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(requested[0])) {
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                return;
            }
            pendingCameraRequests.add(request);
            if (!cameraPromptInFlight) {
                cameraPromptInFlight = true;
                requestPermissions(new String[]{Manifest.permission.CAMERA}, REQUEST_CAMERA);
            }
            return;
        }
        request.deny();
    }

    private void openExternalOrSystemUri(Uri uri) {
        if (uri == null) return;
        String scheme = uri.getScheme();
        if (scheme == null) return;
        if (!("https".equalsIgnoreCase(scheme) || "tel".equalsIgnoreCase(scheme) ||
              "mailto".equalsIgnoreCase(scheme))) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (RuntimeException ignored) {
            // No external handler: keep the native shell on its trusted origin.
        }
    }

    private void reloadTrustedEntry() {
        errorView.setVisibility(View.GONE);
        if (webView == null) createWebView();
        if (!bridgeReady) installOriginBoundNativeBridge();
        String current = webView.getUrl();
        if (current != null && isTrustedOrigin(Uri.parse(current))) webView.loadUrl(current);
        else webView.loadUrl(BuildConfig.NESS_SERVER_ORIGIN + "/suite");
    }

    private void showFatal(String message) {
        if (errorView == null) return;
        progress.setVisibility(View.GONE);
        errorView.setText("NESS SUITE\n\n" + message + "\n\nTap to retry");
        errorView.setVisibility(View.VISIBLE);
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_FILE_PICKER || pendingFileChooser == null) return;
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                int count = data.getClipData().getItemCount();
                results = new Uri[count];
                for (int index = 0; index < count; index++) results[index] = data.getClipData().getItemAt(index).getUri();
            } else if (data.getData() != null) {
                results = new Uri[]{data.getData()};
            }
        }
        pendingFileChooser.onReceiveValue(results);
        pendingFileChooser = null;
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
    protected void onPause() {
        activityResumed = false;
        // Runtime permission sheets temporarily pause this Activity. Do not pause
        // WebView while its getUserMedia PermissionRequest is waiting for the
        // Android CAMERA/RECORD_AUDIO result: doing so can cancel the pending
        // WebView request before onRequestPermissionsResult can grant it.
        boolean mediaPermissionPromptInFlight = cameraPromptInFlight || microphonePromptInFlight;
        if (webView != null && !NativeCallMediaSessionService.hasActiveSession()
                && !NativeConferenceMediaSessionService.hasActiveSession()
                && !mediaPermissionPromptInFlight) {
            webView.onPause();
        }
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        activityResumed = true;
        if (webView != null) webView.onResume();
        NativeSuiteNotificationRegistrar.onActivityResume(this);
    }

    static void onConferenceMediaLeaseExpired(String conferenceId) {
        if (conferenceId == null || !CONFERENCE_ID_PATTERN.matcher(conferenceId).matches()) return;
        MainActivity current = activeInstance;
        if (current == null) return;
        current.runOnUiThread(() -> {
            if (current.webView == null || current.isFinishing()) return;
            current.webView.evaluateJavascript(
                "(async()=>{try{if(window.NessVoiceConferenceMedia)await window.NessVoiceConferenceMedia.disconnect({manual:false,reason:'lease_lost'});}catch(e){}return true;})()",
                null);
        });
    }

    @Override
    protected void onDestroy() {
        NativeConferenceMediaSessionService.stopActive(this);
        if (activeInstance == this) activeInstance = null;
        for (PermissionRequest request : pendingAudioRequests) request.deny();
        pendingAudioRequests.clear();
        for (PermissionRequest request : pendingCameraRequests) request.deny();
        pendingCameraRequests.clear();
        if (pendingFileChooser != null) {
            pendingFileChooser.onReceiveValue(null);
            pendingFileChooser = null;
        }
        if (webView != null) {
            webView.stopLoading();
            webView.setWebChromeClient(null);
            webView.setWebViewClient(null);
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}

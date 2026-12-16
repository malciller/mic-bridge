package dev.micbridge.helper;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.app.Activity;
import android.app.AppOpsManager;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.graphics.Path;
import android.graphics.Rect;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.cert.Certificate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Enumeration;
import java.util.List;

public class PermissionWalkService extends AccessibilityService {
    private static final int PHASE_IDLE = 0;
    private static final int PHASE_CA = 1;
    private static final int PHASE_PERMISSIONS = 2;

    private static final int TASK_UNKNOWN = -1;
    private static final int TASK_NONE = 0;
    private static final int TASK_NEARBY = 1;

    private static final int CA_SECURITY = 0;
    private static final int CA_CREDENTIALS = 1;
    private static final int CA_CHOOSE_TYPE = 2;
    private static final int CA_WARNING = 3;
    private static final int CA_PICK_FILE = 4;
    private static final int CA_MORE_SECURITY = 5;

    private static final String CA_FILE_NAME = "mic-bridge-ca.crt";

    private static final String[] NEARBY_PERMISSIONS = {
            "android.permission.ACCESS_LOCAL_NETWORK",
            "android.permission.NEARBY_WIFI_DEVICES",
    };

    private static volatile long activeUntil = 0L;
    private static volatile int phase = PHASE_IDLE;
    private static volatile int caStep = CA_SECURITY;
    private static volatile int browserStep = 0;
    private static volatile int activeTask = TASK_UNKNOWN;
    private static volatile long lastAction = 0L;
    private static volatile String targetBrowser = "";
    private static volatile byte[] targetCaDer = null;
    private static volatile String preparedCaStem = "";
    private static volatile boolean needNearby = false;
    private static volatile boolean switching = false;
    private static volatile boolean caPolling = false;
    private static volatile boolean caFileTapped = false;
    private static volatile boolean permissionPolling = false;
    private static volatile boolean scrollLoopRunning = false;
    private static volatile PermissionWalkService instance = null;

    private static void toastStatic(final String message) {
        final PermissionWalkService svc = instance;
        if (svc == null) return;
        new Handler(Looper.getMainLooper()).post(new Runnable() {
            @Override public void run() {
                try {
                    Toast.makeText(svc.getApplicationContext(), message, Toast.LENGTH_SHORT).show();
                } catch (Exception ignored) {}
            }
        });
    }

    public static boolean isConnected() {
        return instance != null;
    }

    public static boolean isCaInstalled(Context context, byte[] caDer) {
        if (caDer == null || caDer.length == 0) return false;
        try {
            KeyStore ks = KeyStore.getInstance("AndroidCAStore");
            ks.load(null, null);
            Enumeration<String> aliases = ks.aliases();
            while (aliases.hasMoreElements()) {
                String alias = aliases.nextElement();
                Certificate cert = ks.getCertificate(alias);
                if (cert != null && Arrays.equals(cert.getEncoded(), caDer)) return true;
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    private static String opForPermission(String permission) {
        if ("android.permission.NEARBY_WIFI_DEVICES".equals(permission)) {
            return "android:nearby_wifi_devices";
        }
        if ("android.permission.BLUETOOTH_SCAN".equals(permission)) {
            return "android:bluetooth_scan";
        }
        if ("android.permission.BLUETOOTH_CONNECT".equals(permission)) {
            return "android:bluetooth_connect";
        }
        if ("android.permission.BLUETOOTH_ADVERTISE".equals(permission)) {
            return "android:bluetooth_advertise";
        }
        return null;
    }

    private static boolean appOpAllows(Context context, String packageName, String op) {
        if (op == null) return false;
        try {
            PackageManager pm = context.getPackageManager();
            ApplicationInfo info = pm.getApplicationInfo(packageName, 0);
            AppOpsManager ops = (AppOpsManager) context.getSystemService(Context.APP_OPS_SERVICE);
            if (ops == null) return false;
            int mode = ops.unsafeCheckOpNoThrow(op, info.uid, packageName);
            return mode == AppOpsManager.MODE_ALLOWED
                    || mode == AppOpsManager.MODE_FOREGROUND;
        } catch (Exception ignored) {
            return false;
        }
    }

    public static boolean isPermissionGranted(Context context, String packageName, String permission) {
        if (packageName == null || packageName.isEmpty()) return false;
        try {
            if (appOpAllows(context, packageName, opForPermission(permission))) return true;
        } catch (Exception ignored) {
        }
        try {
            PackageManager pm = context.getPackageManager();
            if (pm.checkPermission(permission, packageName)
                    == PackageManager.PERMISSION_GRANTED) {
                return true;
            }
            PackageInfo info = pm.getPackageInfo(packageName, PackageManager.GET_PERMISSIONS);
            if (info.requestedPermissions != null && info.requestedPermissionsFlags != null) {
                for (int i = 0; i < info.requestedPermissions.length; i++) {
                    if (permission.equals(info.requestedPermissions[i])
                            && i < info.requestedPermissionsFlags.length) {
                        if ((info.requestedPermissionsFlags[i]
                                & PackageInfo.REQUESTED_PERMISSION_GRANTED) != 0) {
                            return true;
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    public static boolean isNearbyGranted(Context context, String packageName) {
        if (packageName == null || packageName.isEmpty()) return true;
        try {
            PackageManager pm = context.getPackageManager();
            PackageInfo info = pm.getPackageInfo(packageName, PackageManager.GET_PERMISSIONS);
            if (info.requestedPermissions == null) return true;
            for (int i = 0; i < info.requestedPermissions.length; i++) {
                String requested = info.requestedPermissions[i];
                for (String candidate : NEARBY_PERMISSIONS) {
                    if (!candidate.equals(requested)) continue;
                    if (info.requestedPermissionsFlags != null
                            && i < info.requestedPermissionsFlags.length
                            && (info.requestedPermissionsFlags[i]
                                    & PackageInfo.REQUESTED_PERMISSION_GRANTED) != 0) {
                        continue;
                    }
                    if (!isPermissionGranted(context, packageName, requested)) return false;
                }
            }
            return true;
        } catch (Exception ignored) {
            // Can't inspect the browser's manifest; don't trap the user in a loop.
            return true;
        }
    }

    public static String getAppUrl(Context context) {
        String saved = "";
        try {
            saved = context.getSharedPreferences("micbridge", Context.MODE_PRIVATE)
                    .getString("app_url", "");
        } catch (Exception ignored) {
        }
        boolean savedValid = saved != null
                && (saved.startsWith("https://") || saved.startsWith("http://"));
        String embedded = "";
        try (InputStream in = context.getResources().openRawResource(R.raw.mic_bridge_url)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[256];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            embedded = out.toString("UTF-8").trim();
        } catch (Exception ignored) {
        }
        boolean embeddedValid = embedded.startsWith("https://") || embedded.startsWith("http://");
        if (embeddedValid) {
            if (savedValid) {
                try {
                    Uri s = Uri.parse(saved);
                    Uri e = Uri.parse(embedded);
                    String sHost = s.getHost() == null ? "" : s.getHost();
                    String eHost = e.getHost() == null ? "" : e.getHost();
                    if (sHost.equalsIgnoreCase(eHost)) return saved;
                    if (s.getEncodedQuery() != null || s.getEncodedFragment() != null) {
                        Uri.Builder builder = e.buildUpon();
                        if (s.getEncodedQuery() != null) builder.encodedQuery(s.getEncodedQuery());
                        if (s.getEncodedFragment() != null) {
                            builder.encodedFragment(s.getEncodedFragment());
                        }
                        return builder.build().toString();
                    }
                } catch (Exception ignored) {
                }
            }
            // The onboarding flow uses the direct LAN IP, which is reachable even
            // when the browser cannot resolve the TLS hostname.
            return embedded;
        }
        return savedValid ? saved : "";
    }

    public static boolean openAppUrl(Context context) {
        String url = getAppUrl(context);
        if (url.isEmpty()) return false;
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
            if (!(context instanceof Activity)) {
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            }
            context.startActivity(intent);
            context.getSharedPreferences("micbridge", Context.MODE_PRIVATE).edit()
                    .putBoolean("completion_redirected", true).apply();
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    public static boolean prepareCaFile(Context context, byte[] caDer) {
        if (caDer == null || Build.VERSION.SDK_INT < 29) return false;
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(caDer);
            StringBuilder hex = new StringBuilder();
            for (int i = 0; i < 4; i++) hex.append(String.format("%02x", digest[i]));
            String stem = "mic-bridge-ca-" + hex;
            preparedCaStem = stem;
            String fileName = stem + ".crt";

            SharedPreferences prefs = context.getSharedPreferences(
                    "micbridge", Context.MODE_PRIVATE);
            String oldUri = prefs.getString("ca_uri", null);
            if (oldUri != null) {
                try {
                    context.getContentResolver().delete(Uri.parse(oldUri), null, null);
                } catch (Exception ignored) {
                }
            }
            ContentValues values = new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
            values.put(MediaStore.Downloads.MIME_TYPE, "application/x-x509-ca-cert");
            values.put(MediaStore.Downloads.IS_PENDING, 1);
            Uri uri = context.getContentResolver().insert(
                    MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
            if (uri == null) return false;
            try (OutputStream out = context.getContentResolver().openOutputStream(uri)) {
                if (out == null) return false;
                out.write(caDer);
            }
            values.clear();
            values.put(MediaStore.Downloads.IS_PENDING, 0);
            context.getContentResolver().update(uri, values, null, null);
            prefs.edit()
                    .putString("ca_uri", uri.toString())
                    .putString("ca_stem", stem)
                    .apply();
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    private int currentMissingTask() {
        if (needNearby && !isNearbyGranted(getApplicationContext(), targetBrowser)) {
            return TASK_NEARBY;
        }
        return TASK_NONE;
    }

    public static void beginSetup(String browserPackage, boolean automate,
                                  byte[] caDer, boolean needCa,
                                  boolean needNearbyArg) {
        targetBrowser = browserPackage == null ? "" : browserPackage;
        targetCaDer = caDer;
        if ((preparedCaStem == null || preparedCaStem.isEmpty()) && instance != null) {
            preparedCaStem = instance.getApplicationContext()
                    .getSharedPreferences("micbridge", Context.MODE_PRIVATE)
                    .getString("ca_stem", "");
        }
        needNearby = needNearbyArg;
        caStep = CA_SECURITY;
        browserStep = 0;
        activeTask = TASK_UNKNOWN;
        lastAction = 0L;
        switching = false;
        caPolling = false;
        caFileTapped = false;
        permissionPolling = false;
        scrollLoopRunning = false;
        if (!automate) {
            phase = PHASE_IDLE;
            activeUntil = 0L;
            toastStatic("Accessibility walkthrough is off");
            return;
        }
        if (needCa) {
            phase = PHASE_CA;
            activeUntil = SystemClock.uptimeMillis() + 600000L;
            toastStatic("Walkthrough active: installing mic-bridge CA");
        } else {
            phase = PHASE_PERMISSIONS;
            activeUntil = SystemClock.uptimeMillis() + 180000L;
            PermissionWalkService svc = instance;
            if (svc != null) activeTask = svc.currentMissingTask();
            toastStatic("Walkthrough active: checking browser permissions");
        }
    }

    public static void beginWalkthrough(String browserPackage, boolean automate) {
        beginSetup(browserPackage, automate, null, false, false);
    }

    public static void endWalkthrough() {
        phase = PHASE_IDLE;
        activeUntil = 0L;
        caStep = CA_SECURITY;
        browserStep = 0;
        activeTask = TASK_UNKNOWN;
        needNearby = false;
        switching = false;
        caPolling = false;
        caFileTapped = false;
        permissionPolling = false;
        scrollLoopRunning = false;
    }

    @Override
    public void onServiceConnected() {
        super.onServiceConnected();
        instance = this;
        toastStatic("mic-bridge helper accessibility connected");
    }

    @Override
    public void onDestroy() {
        if (instance == this) instance = null;
        super.onDestroy();
    }

    @Override
    public void onInterrupt() {
        endWalkthrough();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        long now = SystemClock.uptimeMillis();
        if (phase == PHASE_IDLE || activeUntil == 0L) return;
        if (now > activeUntil) {
            endWalkthrough();
            return;
        }
        if (switching) return;
        if (now - lastAction < 200L) return;
        if (event == null) return;
        CharSequence pkgSeq = event.getPackageName();
        String pkg = pkgSeq == null ? "" : pkgSeq.toString().toLowerCase();
        if (pkg.equals(getPackageName().toLowerCase())) return;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return;

        if (phase == PHASE_CA) {
            if (isCaInstalled(getApplicationContext(), targetCaDer)) {
                finishCaPhase();
                return;
            }
            // While the installer processes the selected file, keep allowing only
            // the picker's "Done" confirmation to be tapped.
            if (caPolling) {
                if (caFileTapped && isPickerScreen(root, pkg)) {
                    handleCaScreen(root, pkg, now);
                }
                return;
            }
            handleCaScreen(root, pkg, now);
            return;
        }

        if (phase != PHASE_PERMISSIONS) return;
        if (!(pkg.contains("settings") || pkg.contains("permissioncontroller"))) return;

        int missing = currentMissingTask();
        if (missing == TASK_NONE) {
            completeSetup();
            return;
        }
        if (missing != activeTask) {
            activeTask = missing;
            browserStep = 0;
            lastAction = now;
            openBrowserAppInfo();
            return;
        }
        if (browserStep == 3 || permissionPolling) return;
        handleBrowserPermission(root, now);
    }

    private String caFileNeedle() {
        return (preparedCaStem == null || preparedCaStem.isEmpty())
                ? "mic-bridge-ca" : preparedCaStem;
    }

    private boolean isPickerScreen(AccessibilityNodeInfo root, String pkg) {
        return pkg.contains("documents") || pkg.contains("myfiles")
                || pkg.contains("file")
                || findContains(root, new String[]{
                        caFileNeedle(), "select item", "show roots", "internal storage"
                }) != null;
    }

    private void handleCaScreen(AccessibilityNodeInfo root, String pkg, long now) {
        String needle = caFileNeedle();
        boolean picker = isPickerScreen(root, pkg);
        if (picker) {
            caStep = CA_PICK_FILE;
            if (caFileTapped) {
                if (tapText(root, new String[]{"done"})) {
                    caFileTapped = false;
                    lastAction = now;
                    toastStatic("Confirming certificate selection");
                }
                return;
            }
            if (selectPickerFile(root, needle)) {
                lastAction = now;
                caFileTapped = true;
                toastStatic("Selected mic-bridge-ca.crt");
                if (!caPolling) {
                    caPolling = true;
                    pollCaInstalled(0);
                }
                return;
            }
            if (tapText(root, new String[]{"downloads", "download"})) {
                lastAction = now;
                toastStatic("Opening Download folder");
                return;
            }
            if (tapText(root, new String[]{
                    "show roots", "open navigation drawer", "navigation drawer"
            })) {
                lastAction = now;
                return;
            }
            return;
        }

        // Screen-driven flow: recognize whichever page is currently visible so
        // manual taps that race the automation don't leave the state behind.
        if (clickText(root, new String[]{"install anyway"}, false)) {
            caStep = CA_PICK_FILE;
            lastAction = now;
            toastStatic("Confirm screen lock, then pick mic-bridge-ca.crt");
            return;
        }
        if (clickText(root, new String[]{"ca certificate"}, false)) {
            caStep = CA_WARNING;
            lastAction = now;
            toastStatic("Chose CA certificate");
            return;
        }
        if (clickText(root, new String[]{
                "install from device storage", "install from local device",
                "install from local storage", "install a certificate",
                "install from storage", "install certificate",
                "install ca certificate"
        }, false)) {
            caStep = CA_CHOOSE_TYPE;
            lastAction = now;
            toastStatic("Opened Install certificate");
            return;
        }
        if (clickText(root, new String[]{
                "encryption & credentials", "encryption and credentials",
                "encryption & credential", "encryption and credential"
        }, false)) {
            caStep = CA_CREDENTIALS;
            lastAction = now;
            toastStatic("Opened Encryption & credentials");
            return;
        }
        if (caStep == CA_MORE_SECURITY
                || findContains(root, new String[]{
                        "credential storage", "credentials storage"
                }) != null) {
            caStep = CA_MORE_SECURITY;
            startMoreSecurityScrollLoop();
            return;
        }
        if (clickText(root, new String[]{
                "more security settings", "security advanced settings"
        }, false)) {
            caStep = CA_MORE_SECURITY;
            lastAction = now;
            toastStatic("Opened more security settings");
            startMoreSecurityScrollLoop();
            return;
        }
        if (pkg.contains("settings")
                && (caStep == CA_SECURITY || caStep == CA_CREDENTIALS)) {
            scrollForward(root);
            lastAction = now;
        }
    }

    private void handleBrowserPermission(AccessibilityNodeInfo root, long now) {
        if (browserStep == 0) {
            if (clickText(root, new String[]{"permissions"}, true)
                    || clickText(root, new String[]{"permissions"}, false)) {
                browserStep = 1;
                lastAction = now;
                toastStatic("Opened Permissions");
                return;
            }
            scrollForward(root);
            lastAction = now;
            return;
        }
        if (browserStep == 1) {
            if (clickText(root, new String[]{
                    "nearby devices", "nearby wi-fi devices"
            }, true)
                    || clickText(root, new String[]{
                    "nearby devices", "nearby wi-fi devices"
            }, false)
                    || clickText(root, new String[]{"nearby"}, true)) {
                browserStep = 2;
                lastAction = now;
                toastStatic("Opened Nearby devices");
                return;
            }
            scrollForward(root);
            lastAction = now;
            return;
        }
        if (browserStep == 2) {
            AccessibilityNodeInfo toggle = findTaskToggle(root, activeTask);
            if (toggle != null) {
                if (toggle.isChecked()) {
                    browserStep = 3;
                    lastAction = now;
                    pollPermissionTask(0);
                    return;
                }
                if (toggle.isEnabled() && toggle.performAction(
                        AccessibilityNodeInfo.ACTION_CLICK)) {
                    browserStep = 3;
                    lastAction = now;
                    toastStatic("Enabling Nearby devices");
                    pollPermissionTask(0);
                }
                return;
            }
            if (clickAllowOption(root)) {
                browserStep = 3;
                lastAction = now;
                toastStatic("Allowing Nearby devices");
                pollPermissionTask(0);
            }
        }
    }

    private void startMoreSecurityScrollLoop() {
        if (scrollLoopRunning) return;
        scrollLoopRunning = true;
        final Handler handler = new Handler(Looper.getMainLooper());
        handler.post(new Runnable() {
            int attempts = 0;

            @Override public void run() {
                if (phase != PHASE_CA || caStep != CA_MORE_SECURITY) {
                    scrollLoopRunning = false;
                    return;
                }
                AccessibilityNodeInfo root = getRootInActiveWindow();
                if (root != null && clickText(root, new String[]{
                        "install from device storage", "install from local device",
                        "install from local storage"
                }, false)) {
                    caStep = CA_CHOOSE_TYPE;
                    lastAction = SystemClock.uptimeMillis();
                    scrollLoopRunning = false;
                    toastStatic("Opened Install from device storage");
                    return;
                }
                if (attempts++ >= 20) {
                    scrollLoopRunning = false;
                    return;
                }
                scrollForward(root);
                handler.postDelayed(this, 350L);
            }
        });
    }

    private void finishCaPhase() {
        if (phase != PHASE_CA || switching) return;
        switching = true;
        toastStatic("CA installed; checking browser permissions");
        new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
            @Override public void run() {
                switching = false;
                if (phase != PHASE_CA) return;
                phase = PHASE_PERMISSIONS;
                browserStep = 0;
                caStep = CA_SECURITY;
                caPolling = false;
                lastAction = 0L;
                activeUntil = SystemClock.uptimeMillis() + 180000L;
                activeTask = currentMissingTask();
                if (activeTask == TASK_NONE) {
                    completeSetup();
                    return;
                }
                openBrowserAppInfo();
            }
        }, 500L);
    }

    private void pollCaInstalled(final int attempt) {
        if (phase != PHASE_CA) return;
        if (isCaInstalled(getApplicationContext(), targetCaDer)) {
            finishCaPhase();
            return;
        }
        if (attempt >= 15) {
            caPolling = false;
            toastStatic("Could not confirm CA install; stopping walkthrough");
            endWalkthrough();
            return;
        }
        new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
            @Override public void run() {
                if (phase != PHASE_CA) return;
                if (isCaInstalled(getApplicationContext(), targetCaDer)) {
                    finishCaPhase();
                } else {
                    pollCaInstalled(attempt + 1);
                }
            }
        }, 700L);
    }

    private void pollPermissionTask(final int attempt) {
        permissionPolling = true;
        if (phase != PHASE_PERMISSIONS) return;
        if (currentMissingTask() != activeTask) {
            permissionPolling = false;
            afterPermissionTaskDone();
            return;
        }
        if (attempt >= 15) {
            permissionPolling = false;
            toastStatic("Could not confirm permission; stopping walkthrough");
            endWalkthrough();
            return;
        }
        new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
            @Override public void run() {
                if (phase != PHASE_PERMISSIONS) return;
                if (currentMissingTask() != activeTask) {
                    permissionPolling = false;
                    afterPermissionTaskDone();
                } else {
                    pollPermissionTask(attempt + 1);
                }
            }
        }, 700L);
    }

    private void afterPermissionTaskDone() {
        int next = currentMissingTask();
        if (next == TASK_NONE) {
            completeSetup();
            return;
        }
        activeTask = next;
        browserStep = 0;
        lastAction = 0L;
        permissionPolling = false;
        openBrowserAppInfo();
    }

    private void completeSetup() {
        if (phase == PHASE_IDLE) return;
        final PermissionWalkService svc = this;
        endWalkthrough();
        toastStatic("mic-bridge setup complete — opening mic-bridge");
        new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
            @Override public void run() {
                try {
                    Intent intent = new Intent(MainActivity.ACTION_OPEN_APP);
                    intent.setClassName(svc.getPackageName(), MainActivity.class.getName());
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
                    svc.getApplicationContext().startActivity(intent);
                } catch (Exception exc) {
                    if (!openAppUrl(svc.getApplicationContext())) {
                        toastStatic("Setup complete — open mic-bridge in the browser");
                    }
                }
            }
        }, 700L);
    }

    private void openBrowserAppInfo() {
        try {
            Intent intent = new Intent(MainActivity.ACTION_OPEN_BROWSER_APP_INFO);
            intent.setClassName(getPackageName(), MainActivity.class.getName());
            intent.putExtra("browser", targetBrowser);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            getApplicationContext().startActivity(intent);
        } catch (Exception exc) {
            toastStatic("Could not open browser App info: " + exc.getMessage());
            endWalkthrough();
        }
    }

    private boolean tapText(AccessibilityNodeInfo root, String[] needles) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        for (String needle : needles) {
            for (AccessibilityNodeInfo node : nodes) {
                if (!matchesText(node, needle, false)) continue;
                AccessibilityNodeInfo clickable = nearestClickable(node);
                AccessibilityNodeInfo target = clickable != null ? clickable : node;
                Rect bounds = new Rect();
                target.getBoundsInScreen(bounds);
                if (bounds.width() <= 0 || bounds.height() <= 0) continue;
                boolean gestureOk = false;
                boolean clickOk = false;
                try {
                    Path tap = new Path();
                    tap.moveTo(bounds.exactCenterX(), bounds.exactCenterY());
                    GestureDescription gesture = new GestureDescription.Builder()
                            .addStroke(new GestureDescription.StrokeDescription(tap, 0, 60))
                            .build();
                    gestureOk = dispatchGesture(gesture, null, null);
                } catch (Exception ignored) {
                }
                if (!gestureOk) clickOk = clickNode(node);
                if (gestureOk || clickOk) return true;
            }
        }
        return false;
    }

    private boolean selectPickerFile(AccessibilityNodeInfo root, String needle) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        AccessibilityNodeInfo fileNode = null;
        for (AccessibilityNodeInfo node : nodes) {
            if (matchesText(node, needle, false)) {
                fileNode = node;
                break;
            }
        }
        if (fileNode == null) return false;
        Rect fileBounds = new Rect();
        fileNode.getBoundsInScreen(fileBounds);
        AccessibilityNodeInfo control = null;
        for (AccessibilityNodeInfo node : nodes) {
            if (node == fileNode) continue;
            Rect bounds = new Rect();
            node.getBoundsInScreen(bounds);
            if (bounds.width() <= 0 || bounds.height() <= 0) continue;
            boolean sameRow = bounds.centerY() >= fileBounds.top - 100
                    && bounds.centerY() <= fileBounds.bottom + 100;
            if (!sameRow) continue;
            String cls = node.getClassName() == null ? "" : node.getClassName().toString();
            boolean checkable = node.isCheckable()
                    || cls.toLowerCase().contains("checkbox")
                    || cls.toLowerCase().contains("toggle");
            if (control == null && checkable) control = node;
        }
        if (control != null && clickNode(control)) return true;
        try {
            float x = fileBounds.left > 40
                    ? Math.max(30f, fileBounds.left * 0.35f)
                    : Math.max(30f, fileBounds.centerX());
            Path tap = new Path();
            tap.moveTo(x, fileBounds.exactCenterY());
            GestureDescription gesture = new GestureDescription.Builder()
                    .addStroke(new GestureDescription.StrokeDescription(tap, 0, 60))
                    .build();
            return dispatchGesture(gesture, null, null);
        } catch (Exception ignored) {
            return false;
        }
    }

    private static AccessibilityNodeInfo findTaskToggle(AccessibilityNodeInfo root, int task) {
        String[] labels = new String[]{"nearby devices", "nearby wi-fi devices", "nearby"};
        AccessibilityNodeInfo label = findContains(root, labels);
        if (label != null) {
            AccessibilityNodeInfo clickable = nearestClickable(label);
            if (clickable != null && clickable.isCheckable()) return clickable;
        }
        return findFirstCheckable(root);
    }

    private boolean clickAllowOption(AccessibilityNodeInfo root) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        String[] options = new String[]{"allow nearby devices", "allow", "allow all"};
        for (String option : options) {
            for (AccessibilityNodeInfo node : nodes) {
                if (!matchesText(node, option, true)) continue;
                if (clickNode(node)) return true;
            }
        }
        return false;
    }

    private boolean clickText(AccessibilityNodeInfo root, String[] needles, boolean exact) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        for (String needle : needles) {
            for (AccessibilityNodeInfo node : nodes) {
                if (!matchesText(node, needle, exact)) continue;
                if (clickNode(node)) return true;
            }
        }
        return false;
    }

    private static boolean matchesText(AccessibilityNodeInfo node, String needle, boolean exact) {
        CharSequence text = node.getText();
        if (text != null) {
            String value = text.toString().toLowerCase().trim();
            if (exact ? value.equals(needle) : value.contains(needle)) return true;
        }
        CharSequence desc = node.getContentDescription();
        if (desc != null) {
            String value = desc.toString().toLowerCase().trim();
            if (exact ? value.equals(needle) : value.contains(needle)) return true;
        }
        return false;
    }

    private static AccessibilityNodeInfo findFirstCheckable(AccessibilityNodeInfo root) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        for (AccessibilityNodeInfo node : nodes) {
            if (node.isCheckable()) return node;
        }
        return null;
    }

    private boolean clickNode(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo clickable = nearestClickable(node);
        AccessibilityNodeInfo target = clickable != null ? clickable : node;
        if ((target.isClickable() || target.isCheckable())
                && target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
            return true;
        }
        try {
            Rect bounds = new Rect();
            target.getBoundsInScreen(bounds);
            if (bounds.width() <= 0 || bounds.height() <= 0) return false;
            Path tap = new Path();
            tap.moveTo(bounds.exactCenterX(), bounds.exactCenterY());
            GestureDescription gesture = new GestureDescription.Builder()
                    .addStroke(new GestureDescription.StrokeDescription(tap, 0, 60))
                    .build();
            return dispatchGesture(gesture, null, null);
        } catch (Exception ignored) {
            return false;
        }
    }

    private static AccessibilityNodeInfo nearestClickable(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo current = node;
        for (int i = 0; current != null && i < 10; i++) {
            if (current.isClickable() || current.isCheckable()) return current;
            AccessibilityNodeInfo parent = current.getParent();
            current = parent;
        }
        return null;
    }

    private void scrollForward(AccessibilityNodeInfo root) {
        try {
            int w = getResources().getDisplayMetrics().widthPixels;
            int h = getResources().getDisplayMetrics().heightPixels;
            Path path = new Path();
            path.moveTo(w / 2f, h * 0.84f);
            path.lineTo(w / 2f, h * 0.18f);
            GestureDescription gesture = new GestureDescription.Builder()
                    .addStroke(new GestureDescription.StrokeDescription(path, 0, 180))
                    .build();
            if (dispatchGesture(gesture, null, null)) return;
        } catch (Exception ignored) {
        }
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        for (AccessibilityNodeInfo node : nodes) {
            if (!node.isScrollable()) continue;
            if (node.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) return;
        }
    }

    private static String normalized(AccessibilityNodeInfo node) {
        StringBuilder sb = new StringBuilder();
        CharSequence text = node.getText();
        if (text != null) sb.append(text.toString().toLowerCase().trim());
        CharSequence desc = node.getContentDescription();
        if (desc != null) {
            if (sb.length() > 0) sb.append(' ');
            sb.append(desc.toString().toLowerCase().trim());
        }
        return sb.toString();
    }

    private static AccessibilityNodeInfo findContains(AccessibilityNodeInfo root, String[] needles) {
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes);
        for (AccessibilityNodeInfo node : nodes) {
            for (String needle : needles) {
                if (matchesText(node, needle, false)) return node;
            }
        }
        return null;
    }

    private static void collect(AccessibilityNodeInfo node, List<AccessibilityNodeInfo> out) {
        if (node == null || out.size() > 2000) return;
        out.add(node);
        int count = node.getChildCount();
        for (int i = 0; i < count; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) collect(child, out);
        }
    }
}

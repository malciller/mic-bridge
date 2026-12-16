package dev.micbridge.helper;

import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.Activity;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.security.KeyChain;
import android.text.TextUtils;
import android.util.Base64;
import android.view.View;
import android.view.ViewGroup;
import android.view.accessibility.AccessibilityManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.List;

public class MainActivity extends Activity {
    public static final String ACTION_OPEN_BROWSER_APP_INFO =
            "dev.micbridge.helper.OPEN_BROWSER_APP_INFO";
    public static final String ACTION_OPEN_APP =
            "dev.micbridge.helper.OPEN_APP";
    private static final String DEFAULT_BROWSER = "com.vivaldi.browser";
    private static final int REQ_CA = 42;
    private String browserPackage = DEFAULT_BROWSER;
    private boolean browserFromIntent = false;
    private boolean waitingForAccessibility = false;
    private boolean waitingForRestrictedSettings = false;
    private boolean walkthroughRunning = false;
    private boolean appInfoOnly = false;
    private byte[] caDer = null;
    private boolean caLaunched = false;
    private TextView statusView;
    private TextView checklistView;
    private View step1Group;
    private View step2Group;
    private View step3Group;
    private Button step1Button;
    private TextView step1NoteView;
    private Button step3Button;
    private Button installCaBtn;
    private final Handler stateHandler = new Handler(Looper.getMainLooper());
    private Runnable pendingStateCheck;

    private static boolean isPackageName(String value) {
        return value != null && value.matches("[A-Za-z0-9_]+(\\.[A-Za-z0-9_]+)+");
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        handleIntent(getIntent());
        if (!browserFromIntent) browserPackage = detectDefaultBrowser();
        loadEmbeddedCa();
        if (appInfoOnly) {
            launchAppInfo();
            return;
        }
        buildUi();
        if (handleSpecialAction(getIntent())) return;
        continueSetup();
    }

    private boolean handleSpecialAction(Intent intent) {
        if (intent == null) return false;
        String action = intent.getAction();
        if (ACTION_OPEN_BROWSER_APP_INFO.equals(action)) {
            String pkg = intent.getStringExtra("browser");
            if (isPackageName(pkg)) browserPackage = pkg;
            refreshChecklist();
            openBrowserAppInfo();
            return true;
        }
        if (ACTION_OPEN_APP.equals(action)) {
            refreshChecklist();
            redirectToApp();
            return true;
        }
        return false;
    }

    private void continueSetup() {
        refreshChecklist();
        if (setupComplete()) {
            redirectToApp();
        } else {
            showCurrentStatus();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_CA) {
            continueSetup();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (handleSpecialAction(intent)) return;
        handleIntent(intent);
        if (!browserFromIntent) browserPackage = detectDefaultBrowser();
        loadEmbeddedCa();
        if (appInfoOnly) {
            launchAppInfo();
        } else {
            refreshChecklist();
            if (setupComplete()) {
                redirectToApp();
            } else {
                showCurrentStatus();
            }
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        walkthroughRunning = false;
        refreshChecklist();
        scheduleStateCheck(350L);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            refreshChecklist();
            scheduleStateCheck(200L);
        }
    }

    private void scheduleStateCheck(long delay) {
        if (pendingStateCheck != null) stateHandler.removeCallbacks(pendingStateCheck);
        pendingStateCheck = new Runnable() {
            @Override public void run() {
                pendingStateCheck = null;
                if (isFinishing() || isDestroyed()) return;
                checkStateNow();
            }
        };
        stateHandler.postDelayed(pendingStateCheck, delay);
    }

    private void checkStateNow() {
        refreshChecklist();
        if (waitingForRestrictedSettings) {
            waitingForRestrictedSettings = false;
            getSharedPreferences("micbridge", MODE_PRIVATE).edit()
                    .putBoolean("restricted_done", true)
                    .putBoolean("access_rejected", false)
                    .putBoolean("used_restricted_step", true)
                    .apply();
            refreshChecklist();
            if (!isAccessibilityEnabled() && statusView != null) {
                statusView.setText("Restricted settings allowed. Tap 3 · Enable Accessibility again.");
            }
            return;
        }
        if (waitingForAccessibility) {
            waitingForAccessibility = false;
            if (isAccessibilityEnabled()) {
                getSharedPreferences("micbridge", MODE_PRIVATE).edit()
                        .putBoolean("restricted_done", false)
                        .putBoolean("access_rejected", false)
                        .apply();
                if (statusView != null) {
                    statusView.setText("Accessibility enabled. Tap " + finalStepNumber()
                            + " · Install CA & continue to browser permissions when ready.");
                }
            } else {
                // Android only adds "Allow restricted settings" to the App info
                // overflow menu after the Accessibility switch is rejected once.
                getSharedPreferences("micbridge", MODE_PRIVATE).edit()
                        .putBoolean("access_rejected", true)
                        .putBoolean("restricted_done", false)
                        .putBoolean("used_restricted_step", true)
                        .apply();
                if (statusView != null) {
                    statusView.setText("If Android rejected Accessibility with “Restricted setting”, tap 2 · Allow restricted settings below, then in App info tap ⋮ (top right) → Allow restricted settings.");
                }
                refreshChecklist();
            }
            return;
        }
        if (setupComplete() && !getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("completion_redirected", false)) {
            redirectToApp();
        }
    }

    private void handleIntent(Intent intent) {
        if (intent == null) return;
        Uri data = intent.getData();
        if (data == null) return;
        appInfoOnly = "appinfo".equals(data.getHost())
                || "appinfo".equals(data.getQueryParameter("mode"));
        String pkg = data.getQueryParameter("browser");
        if (isPackageName(pkg)) {
            browserPackage = pkg;
            browserFromIntent = true;
        }
        String appUrl = data.getQueryParameter("url");
        if (appUrl != null && (appUrl.startsWith("https://") || appUrl.startsWith("http://"))) {
            getSharedPreferences("micbridge", MODE_PRIVATE).edit()
                    .putString("app_url", appUrl)
                    .putBoolean("completion_redirected", false)
                    .apply();
        }
        String caB64 = data.getQueryParameter("ca");
        if (!TextUtils.isEmpty(caB64)) {
            try {
                byte[] der = Base64.decode(caB64, Base64.DEFAULT);
                CertificateFactory cf = CertificateFactory.getInstance("X.509");
                X509Certificate cert = (X509Certificate) cf.generateCertificate(
                        new ByteArrayInputStream(der));
                caDer = cert.getEncoded();
            } catch (Exception ignored) {
                caDer = null;
            }
        }
    }

    private String detectDefaultBrowser() {
        try {
            Intent probe = new Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com/"));
            probe.addCategory(Intent.CATEGORY_BROWSABLE);
            ResolveInfo ri = getPackageManager().resolveActivity(
                    probe, PackageManager.MATCH_DEFAULT_ONLY);
            if (ri != null && ri.activityInfo != null
                    && isPackageName(ri.activityInfo.packageName)) {
                return ri.activityInfo.packageName;
            }
        } catch (Exception ignored) {
        }
        return DEFAULT_BROWSER;
    }

    private void loadEmbeddedCa() {
        if (caDer != null) return;
        try (InputStream in = getResources().openRawResource(R.raw.mic_bridge_ca)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            CertificateFactory cf = CertificateFactory.getInstance("X.509");
            X509Certificate cert = (X509Certificate) cf.generateCertificate(
                    new ByteArrayInputStream(out.toByteArray()));
            caDer = cert.getEncoded();
        } catch (Exception ignored) {
            caDer = null;
        }
    }

    private void launchCertInstall() {
        if (caDer == null) {
            continueSetup();
            return;
        }
        if (statusView != null) statusView.setText("Opening Android certificate installer for mic-bridge CA…");
        try {
            Intent install = KeyChain.createInstallIntent();
            install.putExtra(KeyChain.EXTRA_CERTIFICATE, caDer);
            install.putExtra(KeyChain.EXTRA_NAME, "mic-bridge CA");
            startActivityForResult(install, REQ_CA);
        } catch (Exception exc) {
            Toast.makeText(this, "Could not open certificate installer: " + exc.getMessage(),
                    Toast.LENGTH_LONG).show();
            continueSetup();
        }
    }

    private boolean isAccessibilityEnabled() {
        if (PermissionWalkService.isConnected()) return true;
        String enabled = Settings.Secure.getString(
                getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        if (!TextUtils.isEmpty(enabled)) {
            String full = getPackageName() + "/" + PermissionWalkService.class.getName();
            String shortName = getPackageName() + "/." + PermissionWalkService.class.getSimpleName();
            String lower = enabled.toLowerCase();
            if (lower.contains(getPackageName().toLowerCase())
                    && lower.contains(PermissionWalkService.class.getSimpleName().toLowerCase())) {
                return true;
            }
            for (String item : enabled.split(":")) {
                item = item.trim();
                if (item.equalsIgnoreCase(full) || item.equalsIgnoreCase(shortName)) return true;
                ComponentName cn = ComponentName.unflattenFromString(item);
                if (cn != null && getPackageName().equals(cn.getPackageName())
                        && PermissionWalkService.class.getName().equals(cn.getClassName())) {
                    return true;
                }
            }
        }
        try {
            AccessibilityManager am = (AccessibilityManager) getSystemService(ACCESSIBILITY_SERVICE);
            if (am != null) {
                List<AccessibilityServiceInfo> list = am.getEnabledAccessibilityServiceList(
                        AccessibilityServiceInfo.FEEDBACK_ALL_MASK);
                for (AccessibilityServiceInfo info : list) {
                    if (info.getResolveInfo() != null && info.getResolveInfo().serviceInfo != null) {
                        String pkg = info.getResolveInfo().serviceInfo.packageName;
                        String cls = info.getResolveInfo().serviceInfo.name;
                        if (getPackageName().equals(pkg) &&
                                (PermissionWalkService.class.getName().equals(cls) ||
                                 (getPackageName() + ".PermissionWalkService").equals(cls))) {
                            return true;
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(64, 96, 64, 64);
        root.setBackgroundColor(Color.rgb(16, 17, 22));
        setContentView(root);

        TextView title = new TextView(this);
        title.setText("mic-bridge helper");
        title.setTextSize(26);
        title.setTextColor(Color.rgb(242, 243, 245));
        root.addView(title);

        TextView body = new TextView(this);
        body.setText("This helper only opens the Android Settings screens needed to enable the Nearby devices permission for " + browserPackage + ". No network, VPN, or background access is used outside the active walkthrough.");
        body.setTextSize(15);
        body.setTextColor(Color.rgb(190, 194, 204));
        body.setPadding(0, 24, 0, 24);
        root.addView(body);

        statusView = new TextView(this);
        statusView.setTextSize(16);
        statusView.setTextColor(Color.rgb(255, 192, 105));
        statusView.setPadding(0, 0, 0, 16);
        root.addView(statusView);

        checklistView = new TextView(this);
        checklistView.setTextSize(14);
        checklistView.setTextColor(Color.rgb(190, 194, 204));
        checklistView.setLineSpacing(4f, 1f);
        checklistView.setPadding(0, 0, 0, 8);
        root.addView(checklistView);

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = 16;

        LinearLayout step1 = new LinearLayout(this);
        step1.setOrientation(LinearLayout.VERTICAL);
        step1Group = step1;
        root.addView(step1);

        Button enableBtn = new Button(this);
        step1Button = enableBtn;
        enableBtn.setText("1 · Enable Accessibility (opens its switch)");
        enableBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openAccessibilitySettings(); }
        });
        step1.addView(enableBtn, lp);

        TextView step1Note = new TextView(this);
        step1NoteView = step1Note;
        step1Note.setText("Turn on mic-bridge helper in Accessibility once. Android will reject it with “Restricted setting” — that is expected. Come back here and tap step 2 to open helper App info.");
        step1Note.setTextSize(13);
        step1Note.setTextColor(Color.rgb(190, 194, 204));
        step1Note.setPadding(0, 12, 0, 24);
        step1.addView(step1Note);

        LinearLayout step2 = new LinearLayout(this);
        step2.setOrientation(LinearLayout.VERTICAL);
        step2Group = step2;
        root.addView(step2);

        Button restrictedBtn = new Button(this);
        restrictedBtn.setText("2 · Allow restricted settings (opens helper App info)");
        restrictedBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                waitingForRestrictedSettings = true;
                openOwnAppInfo();
            }
        });
        step2.addView(restrictedBtn, lp);

        TextView restrictedNote = new TextView(this);
        restrictedNote.setText("The ⋮ menu only has “Allow restricted settings” after step 1 was rejected once. Tap ⋮ (top right) → Allow restricted settings, come back, and repeat step 1 to turn Accessibility on.");
        restrictedNote.setTextSize(13);
        restrictedNote.setTextColor(Color.rgb(190, 194, 204));
        restrictedNote.setPadding(0, 12, 0, 24);
        step2.addView(restrictedNote);

        LinearLayout step3 = new LinearLayout(this);
        step3.setOrientation(LinearLayout.VERTICAL);
        step3Group = step3;
        root.addView(step3);

        Button continueBtn = new Button(this);
        step3Button = continueBtn;
        continueBtn.setText("4 · Install CA & continue to browser permissions");
        continueBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { startWalkthrough(); }
        });
        step3.addView(continueBtn, lp);

        TextView continueNote = new TextView(this);
        continueNote.setText("Runs automatically once Accessibility is enabled. It checks what is already set up, then only installs the missing CA certificate and Nearby devices permission. The browser will ask for microphone access when you first tap the mic.");
        continueNote.setTextSize(13);
        continueNote.setTextColor(Color.rgb(190, 194, 204));
        continueNote.setPadding(0, 12, 0, 24);
        step3.addView(continueNote);

        Button openAppBtn = new Button(this);
        openAppBtn.setText("Open mic-bridge");
        openAppBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (!PermissionWalkService.openAppUrl(MainActivity.this)) {
                    Toast.makeText(MainActivity.this, "No mic-bridge URL configured",
                            Toast.LENGTH_SHORT).show();
                }
            }
        });
        root.addView(openAppBtn, lp);

        Button manualBtn = new Button(this);
        manualBtn.setText("Open browser App info only");
        manualBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                PermissionWalkService.endWalkthrough();
                launchAppInfo();
            }
        });
        root.addView(manualBtn, lp);
    }

    private boolean setupComplete() {
        boolean ca = caDer == null || PermissionWalkService.isCaInstalled(this, caDer);
        boolean nearby = PermissionWalkService.isNearbyGranted(this, browserPackage);
        return isAccessibilityEnabled() && ca && nearby;
    }

    private String finalStepNumber() {
        return getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("used_restricted_step", false) ? "4" : "2";
    }

    private void refreshChecklist() {
        boolean acc = isAccessibilityEnabled();
        boolean ca = caDer == null || PermissionWalkService.isCaInstalled(this, caDer);
        boolean nearby = PermissionWalkService.isNearbyGranted(this, browserPackage);
        boolean complete = acc && ca && nearby;
        boolean rejected = getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("access_rejected", false);
        boolean restrictedDone = getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("restricted_done", false);
        boolean showStep1 = !acc && !(rejected && !restrictedDone);
        boolean showStep2 = !acc && rejected && !restrictedDone;
        if (step1Group != null) step1Group.setVisibility(showStep1 ? View.VISIBLE : View.GONE);
        if (step1Button != null) {
            step1Button.setText(restrictedDone
                    ? "3 · Enable Accessibility (opens its switch)"
                    : "1 · Enable Accessibility (opens its switch)");
        }
        if (step1NoteView != null) {
            step1NoteView.setText(restrictedDone
                    ? "Restricted settings are allowed. Open the Accessibility switch and turn on mic-bridge helper."
                    : "Turn on mic-bridge helper in Accessibility once. Android will reject it with “Restricted setting” — that is expected. Come back here and tap step 2 to open helper App info.");
        }
        if (step2Group != null) step2Group.setVisibility(showStep2 ? View.VISIBLE : View.GONE);
        if (step3Group != null) {
            step3Group.setVisibility(
                    (acc && !complete && !walkthroughRunning) ? View.VISIBLE : View.GONE);
        }
        if (step3Button != null) {
            step3Button.setText(finalStepNumber()
                    + " · Install CA & continue to browser permissions");
        }
        if (checklistView == null) return;
        if (complete) {
            checklistView.setText("✓ Setup complete");
            checklistView.setTextColor(Color.rgb(52, 199, 89));
            return;
        }
        StringBuilder sb = new StringBuilder();
        if (!acc) sb.append("• Accessibility: needed\n");
        if (!ca) sb.append("• CA certificate: needed\n");
        if (!nearby) sb.append("• Nearby devices: needed");
        checklistView.setText(sb.toString().trim());
        checklistView.setTextColor(Color.rgb(255, 192, 105));
        getSharedPreferences("micbridge", MODE_PRIVATE).edit()
                .putBoolean("completion_redirected", false).apply();
    }

    private void redirectToApp() {
        if (statusView != null) statusView.setText("Setup complete — opening mic-bridge…");
        refreshChecklist();
        if (!PermissionWalkService.openAppUrl(this) && statusView != null) {
            statusView.setText("Setup complete. Tap Open mic-bridge.");
        }
    }

    private void showCurrentStatus() {
        if (statusView == null) return;
        boolean acc = isAccessibilityEnabled();
        if (acc) {
            statusView.setText("Accessibility enabled. Tap " + finalStepNumber()
                    + " · Install CA & continue to browser permissions when ready.");
            return;
        }
        boolean rejected = getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("access_rejected", false);
        boolean restrictedDone = getSharedPreferences("micbridge", MODE_PRIVATE)
                .getBoolean("restricted_done", false);
        if (rejected && !restrictedDone) {
            statusView.setText("If Android rejected Accessibility with “Restricted setting”, tap 2 · Allow restricted settings below, then in App info tap ⋮ (top right) → Allow restricted settings.");
        } else if (restrictedDone) {
            statusView.setText("Restricted settings allowed. Tap 3 · Enable Accessibility again.");
        } else {
            statusView.setText("One-time setup: tap 1 · Enable Accessibility and try to turn it on. Android will reject it once with “Restricted setting”; when you come back, tap 2 · Allow restricted settings to open helper App info and enable it.");
        }
    }

    private void openOwnAppInfo() {
        Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
        intent.setData(Uri.parse("package:" + getPackageName()));
        try {
            startActivity(intent);
        } catch (Exception exc) {
            Toast.makeText(this, "Could not open App info: " + exc.getMessage(),
                    Toast.LENGTH_LONG).show();
        }
    }

    private void openAccessibilitySettings() {
        waitingForAccessibility = true;
        String component = new ComponentName(this, PermissionWalkService.class).flattenToString();
        Intent direct = new Intent("android.settings.ACCESSIBILITY_DETAILS_SETTINGS");
        direct.putExtra(Intent.EXTRA_COMPONENT_NAME, component);
        try {
            if (direct.resolveActivity(getPackageManager()) != null) {
                startActivity(direct);
                return;
            }
        } catch (Exception ignored) {
        }
        Intent intent = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
        intent.putExtra(":settings:fragment_args_key", component);
        Bundle args = new Bundle();
        args.putString(":settings:fragment_args_key", component);
        intent.putExtra(":settings:show_fragment_args", args);
        try {
            startActivity(intent);
        } catch (Exception exc) {
            waitingForAccessibility = false;
            Toast.makeText(this, "Could not open Accessibility settings: " + exc.getMessage(),
                    Toast.LENGTH_LONG).show();
        }
    }

    private void startWalkthrough() {
        refreshChecklist();
        boolean automate = isAccessibilityEnabled();
        if (!automate) {
            if (statusView != null) {
                statusView.setText("Enable Accessibility first (steps 1–2), then continue.");
            }
            return;
        }
        boolean needCa = caDer != null && !PermissionWalkService.isCaInstalled(this, caDer);
        boolean needNearby = !PermissionWalkService.isNearbyGranted(this, browserPackage);
        if (!needCa && !needNearby) {
            PermissionWalkService.endWalkthrough();
            redirectToApp();
            return;
        }
        if (needCa && Build.VERSION.SDK_INT < 29) {
            PermissionWalkService.endWalkthrough();
            launchCertInstall();
            return;
        }
        if (needCa && !PermissionWalkService.prepareCaFile(this, caDer)) {
            Toast.makeText(this, "Could not stage mic-bridge CA in Downloads",
                    Toast.LENGTH_LONG).show();
            return;
        }
        if (statusView != null) {
            statusView.setText(needCa
                    ? "Installing mic-bridge CA certificate through Settings…"
                    : "Opening only the missing browser permissions…");
        }
        PermissionWalkService.beginSetup(
                browserPackage, true, caDer, needCa, needNearby);
        walkthroughRunning = true;
        refreshChecklist();
        if (needCa) {
            try {
                startActivity(new Intent(Settings.ACTION_SECURITY_SETTINGS));
            } catch (Exception exc) {
                PermissionWalkService.endWalkthrough();
                Toast.makeText(this, "Could not open Security settings: " + exc.getMessage(),
                        Toast.LENGTH_LONG).show();
            }
        } else {
            openBrowserAppInfo();
        }
    }

    private void openBrowserAppInfo() {
        Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
        intent.setData(Uri.fromParts("package", browserPackage, null));
        try {
            startActivity(intent);
        } catch (Exception exc) {
            Toast.makeText(this, "Could not open App info: " + exc.getMessage(),
                    Toast.LENGTH_LONG).show();
        }
    }

    private void launchAppInfo() {
        Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
        intent.setData(Uri.fromParts("package", browserPackage, null));
        try {
            startActivity(intent);
        } catch (Exception exc) {
            Toast.makeText(this, "Could not open App info: " + exc.getMessage(),
                    Toast.LENGTH_LONG).show();
            finish();
            return;
        }
        finish();
    }
}

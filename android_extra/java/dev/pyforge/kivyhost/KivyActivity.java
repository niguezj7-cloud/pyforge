package dev.pyforge.kivyhost;

import android.app.Activity;
import android.os.Bundle;
import android.os.Process;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/**
 * Spike: proves PyForge can start a second Activity that lives in its own process (":kivy").
 * It runs no Python and no Kivy yet. It shows which process it is in and writes the same facts to
 * a status file in the app's files dir, which PyForge (a different process) reads back.
 *
 * The constants below must match src/pyforge/kivyhost.py (a unit test checks this).
 */
public class KivyActivity extends Activity {
    public static final String EXTRA_SCRIPT = "dev.pyforge.extra.SCRIPT";
    public static final String EXTRA_PROJECT = "dev.pyforge.extra.PROJECT";
    public static final String STATUS_FILE = "pyforge_kivy_status.txt";

    private String status = "";

    @Override
    protected void onDestroy() {
        writeStatus(status + "state=closed\n");  // PyForge stops following the log when it sees this
        super.onDestroy();
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        String script = orEmpty(getIntent().getStringExtra(EXTRA_SCRIPT));
        String project = orEmpty(getIntent().getStringExtra(EXTRA_PROJECT));
        String process = processName();
        int pid = Process.myPid();

        status = "host=spike\n"
                + "process=" + process + "\n"
                + "pid=" + pid + "\n"
                + "script=" + script + "\n"
                + "project=" + project + "\n";
        writeStatus(status + "state=open\n");

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        int pad = dp(24);
        root.setPadding(pad, pad, pad, pad);

        TextView info = new TextView(this);
        info.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        info.setText("PyForge second Activity\n\n"
                + "process: " + process + "\n"
                + "pid: " + pid + "\n"
                + "script: " + script + "\n"
                + "project: " + project + "\n\n"
                + "Kivy would render here.");
        root.addView(info);

        Button back = new Button(this);
        back.setText("Back to editor");
        back.setOnClickListener(v -> finish());
        root.addView(back);

        setContentView(root);
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }

    private static String orEmpty(String s) {
        return s == null ? "" : s;
    }

    /** The process name is the first NUL-terminated string in /proc/self/cmdline. */
    private static String processName() {
        try (FileInputStream in = new FileInputStream("/proc/self/cmdline")) {
            byte[] buf = new byte[256];
            int n = in.read(buf);
            if (n <= 0) {
                return "unknown";
            }
            String s = new String(buf, 0, n, StandardCharsets.UTF_8);
            int nul = s.indexOf('\0');
            return nul >= 0 ? s.substring(0, nul) : s;
        } catch (IOException e) {
            return "unknown";
        }
    }

    /** Write to a temp file, then rename, so the reader never sees a half-written file. */
    private void writeStatus(String text) {
        File dir = getFilesDir();
        File tmp = new File(dir, STATUS_FILE + ".tmp");
        File dest = new File(dir, STATUS_FILE);
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(text.getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            return;
        }
        if (!tmp.renameTo(dest)) {
            tmp.delete();
        }
    }
}

package dev.pyforge.kivyhost;

import android.os.Bundle;
import android.os.Process;
import android.system.Os;
import android.util.Log;

import org.kivy.android.PythonActivity;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/**
 * The real Kivy host: replaces the spike Activity of the same name when the Kivy runtime is grafted in
 * (see .github/workflows/build-kivy.yml). It lives in its own process (":kivy"), tells PyForge it
 * started, and hands the script to run to the Python side through environment variables, which the
 * PythonActivity base class and the native launcher pass on to CPython.
 *
 * The constants must match src/pyforge/kivyhost.py and android_extra/kivy_host_app/src/pyforge_kivy_entry.py
 * (a unit test checks this).
 */
public class KivyActivity extends PythonActivity {
    private static final String TAG = "pyforge-kivy";

    public static final String EXTRA_SCRIPT = "dev.pyforge.extra.SCRIPT";
    public static final String EXTRA_PROJECT = "dev.pyforge.extra.PROJECT";
    public static final String EXTRA_SITE = "dev.pyforge.extra.SITE";
    public static final String STATUS_FILE = "pyforge_kivy_status.txt";
    public static final String LOG_FILE = "pyforge_kivy.log";
    public static final String ENV_SCRIPT = "PYFORGE_SCRIPT";
    public static final String ENV_PROJECT = "PYFORGE_PROJECT";
    public static final String ENV_SITE = "PYFORGE_SITE";
    public static final String ENV_LOG = "PYFORGE_LOG";

    private File filesDir;
    private String status = "";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        String script = orEmpty(getIntent().getStringExtra(EXTRA_SCRIPT));
        String project = orEmpty(getIntent().getStringExtra(EXTRA_PROJECT));
        String site = orEmpty(getIntent().getStringExtra(EXTRA_SITE));
        File filesDir = getFilesDir();
        try {
            // Must happen before super.onCreate(): that starts the native launcher, which starts CPython.
            Os.setenv(ENV_SCRIPT, script, true);
            Os.setenv(ENV_PROJECT, project, true);
            Os.setenv(ENV_SITE, site, true);
            Os.setenv(ENV_LOG, new File(filesDir, LOG_FILE).getAbsolutePath(), true);
        } catch (Exception e) {
            Log.e(TAG, "could not set the PyForge environment", e);
        }
        this.filesDir = filesDir;
        status = "host=kivy\n"
                + "process=" + processName() + "\n"
                + "pid=" + Process.myPid() + "\n"
                + "script=" + script + "\n"
                + "project=" + project + "\n";
        writeStatus(filesDir, status + "state=open\n");
        super.onCreate(savedInstanceState);
    }

    @Override
    protected void onDestroy() {
        // Before super: SDL's onDestroy may end the process. PyForge stops following the log on this line.
        if (filesDir != null) {
            writeStatus(filesDir, status + "state=closed\n");
        }
        super.onDestroy();
        // CPython cannot be started twice in one process: Kivy's Cython modules (kivy._clock, ...) come up
        // half-initialised and the next launch fails with "cannot import name 'CyClockBase'". Android keeps the
        // process alive after the Activity ends, so end it here: every launch gets a fresh interpreter.
        Process.killProcess(Process.myPid());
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
    private static void writeStatus(File dir, String text) {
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

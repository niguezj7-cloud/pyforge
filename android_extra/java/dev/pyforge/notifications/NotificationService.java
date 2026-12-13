package dev.pyforge.notifications;

import android.app.Notification;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Parcelable;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.util.UUID;

/** Drops each notification into files/inbox as a JSON file for Python to import. */
public class NotificationService extends NotificationListenerService {

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        Notification n = sbn.getNotification();
        if (sbn.getPackageName().equals(getPackageName()) || sbn.isOngoing()
                || (n.flags & Notification.FLAG_GROUP_SUMMARY) != 0) return;

        Bundle e = n.extras;
        String title = str(e.getCharSequence(Notification.EXTRA_TITLE));
        long time = n.when > 0 ? n.when : sbn.getPostTime();

        // Chat apps: save every message, not just the latest preview
        Parcelable[] msgs = e.getParcelableArray(Notification.EXTRA_MESSAGES);
        if (msgs != null && msgs.length > 0) {
            for (Parcelable p : msgs) {
                Bundle m = (Bundle) p;
                String sender = str(m.getCharSequence("sender"));
                String text = str(m.getCharSequence("text"));
                if (!sender.isEmpty()) text = sender + ": " + text;
                save(sbn.getPackageName(), title, text, m.getLong("time", time));
            }
            return;
        }

        String text = str(e.getCharSequence(Notification.EXTRA_BIG_TEXT));
        if (text.isEmpty()) text = str(e.getCharSequence(Notification.EXTRA_TEXT));
        // Inbox-style notifications keep several lines apart from the preview
        CharSequence[] lines = e.getCharSequenceArray(Notification.EXTRA_TEXT_LINES);
        if (lines != null) {
            StringBuilder all = new StringBuilder();
            for (CharSequence line : lines) all.append(str(line)).append('\n');
            if (all.toString().trim().length() > text.length()) text = all.toString().trim();
        }
        if (!title.isEmpty() || !text.isEmpty()) save(sbn.getPackageName(), title, text, time);
    }

    private static String str(CharSequence c) {
        return c == null ? "" : c.toString();
    }

    private void save(String pkg, String title, String text, long time) {
        try {
            PackageManager pm = getPackageManager();
            String app = pkg;
            try {
                app = pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString();
            } catch (PackageManager.NameNotFoundException ignored) { }

            JSONObject o = new JSONObject().put("package", pkg).put("app", app)
                    .put("title", title).put("text", text).put("time", time);

            File dir = new File(getFilesDir(), "notification_inbox");
            dir.mkdirs();
            File tmp = new File(dir, UUID.randomUUID() + ".tmp");
            try (FileOutputStream out = new FileOutputStream(tmp)) {
                out.write(o.toString().getBytes("UTF-8"));
            }
            // Rename so Python never reads a half-written file
            tmp.renameTo(new File(tmp.getPath().replace(".tmp", ".json")));
        } catch (Exception ex) {
            android.util.Log.e("NotificationService", "save failed", ex);
        }
    }
}

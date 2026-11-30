package network.privateness.nesssuite;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import java.util.regex.Pattern;

/** Allowlist contract for non-VoIP NESS SUITE push hints. */
final class SuiteNotificationContract {
    static final String TYPE = "ness_suite_notification";
    static final Pattern EVENT_ID = Pattern.compile("^[A-Za-z0-9_-]{16,96}$");
    static final Pattern DEVICE_ID = Pattern.compile("^nd_[A-Za-z0-9_-]{27}$");
    static final long MAX_TTL_SECONDS = 7L * 24L * 3600L;
    static final class Entry {
        final String title, body, route, channelId, channelName;
        Entry(String title, String body, String route, String channelId, String channelName) {
            this.title=title; this.body=body; this.route=route; this.channelId=channelId; this.channelName=channelName;
        }
    }
    private static final Map<String, Entry> EVENTS;
    private static final Map<String, Entry> SERVICES;
    static {
        Map<String, Entry> m = new HashMap<>();
        Map<String, Entry> services = new HashMap<>();
        Entry tempmail = new Entry("New message received", "Your NESS TempMail inbox has a new message.", "/", "ness_suite_tempmail_v1", "NESS TempMail");
        m.put("tempmail:new_message", tempmail); services.put("tempmail", tempmail);
        Entry burn = new Entry("NESS Burn share accessed", "A download was authorized for one of your Burn shares.", "/burn", "ness_suite_burn_v1", "NESS Burn");
        m.put("burn:drop_accessed", burn); services.put("burn", burn);
        Entry pay = new Entry("NESS Pay payment confirmed", "A transaction was verified and recorded.", "/invoice", "ness_suite_pay_v1", "NESS Pay");
        m.put("pay:payment_received", pay); services.put("pay", pay);
        Entry ssh = new Entry("NESS SSH key activated", "Your public key activation was confirmed.", "/ssh-access", "ness_suite_ssh_v1", "SSH Access");
        m.put("ssh:key_activated", ssh);
        m.put("ssh:license_activated", new Entry("NESS SSH access updated", "Your SSH access license is active.", "/ssh-access", "ness_suite_ssh_v1", "SSH Access"));
        services.put("ssh", ssh);
        Entry storage = new Entry("NESS Storage object created", "A private object was created in your workspace.", "/storage", "ness_suite_storage_v1", "NESS Storage");
        m.put("storage:object_created", storage); services.put("storage", storage);
        Entry wormhole = new Entry("NESS Wormhole access activated", "A paid tool license was activated or extended.", "/wormhole", "ness_suite_wormhole_v1", "NESS Wormhole");
        m.put("wormhole:license_activated", wormhole); services.put("wormhole", wormhole);
        EVENTS = Collections.unmodifiableMap(m);
        SERVICES = Collections.unmodifiableMap(services);
    }
    static Entry lookup(String service, String event) {
        if (service == null || event == null || service.length() > 24 || event.length() > 32) return null;
        return EVENTS.get(service + ":" + event);
    }
    static Entry serviceEntry(String service) {
        if (service == null || service.length() > 24) return null;
        return SERVICES.get(service);
    }
    private SuiteNotificationContract() {}
}

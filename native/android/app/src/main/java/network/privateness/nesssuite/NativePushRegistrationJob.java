package network.privateness.nesssuite;

import android.app.JobParameters;
import android.app.JobService;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.net.Uri;
import android.os.PersistableBundle;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Durable retry wrapper; the FCM token itself is always re-read from Firebase. */
public final class NativePushRegistrationJob extends JobService {
    private static final int JOB_ID = 8421;
    private static final ExecutorService EXECUTOR = Executors.newSingleThreadExecutor();

    static void schedule(Context context) {
        try {
            JobInfo job = new JobInfo.Builder(JOB_ID, new ComponentName(context, NativePushRegistrationJob.class))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .setBackoffCriteria(15_000L, JobInfo.BACKOFF_POLICY_EXPONENTIAL)
                .build();
            JobScheduler scheduler = (JobScheduler) context.getSystemService(Context.JOB_SCHEDULER_SERVICE);
            if (scheduler != null) scheduler.schedule(job);
            NativePushRegistrar.markPending(context);
        } catch (RuntimeException ignored) {
            NativePushRegistrar.markPending(context);
        }
    }

    @Override public boolean onStartJob(JobParameters params) {
        EXECUTOR.execute(() -> {
            boolean voiceComplete = NativePushRegistrar.fetchAndRegister(getApplicationContext());
            boolean suiteComplete = NativeSuiteNotificationRegistrar.fetchAndRegister(getApplicationContext());
            jobFinished(params, !(voiceComplete && suiteComplete));
        });
        return true;
    }

    @Override public boolean onStopJob(JobParameters params) { return true; }
}

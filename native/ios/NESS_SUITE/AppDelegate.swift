import UIKit
import UserNotifications

@main
final class AppDelegate: UIResponder, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    var window: UIWindow?
    private var callCoordinator: NESSCallCoordinator?

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self

        let root = NESSMainViewController()
        let window = UIWindow(frame: UIScreen.main.bounds)
        window.rootViewController = root
        window.backgroundColor = UIColor(red: 8.0 / 255.0, green: 11.0 / 255.0, blue: 16.0 / 255.0, alpha: 1)
        self.window = window
        window.makeKeyAndVisible()

        let coordinator = NESSCallCoordinator.shared
        coordinator.onWebAction = { [weak root] action, callID, eventID, expiresAt in
            DispatchQueue.main.async {
                root?.handleNativeCallAction(action, callID: callID, eventID: eventID, expiresAt: expiresAt)
            }
        }
        callCoordinator = coordinator
        coordinator.start()

        // Refresh OS authorization and retry durable Suite revocations/registrations.
        // This never prompts unless the user explicitly opted in from Device settings.
        NativeSuiteNotificationRegistrar.refreshPermissionState(application: application)
        NativeSuiteNotificationRegistrar.scheduleProcessing()
        return true
    }

    func applicationDidBecomeActive(_ application: UIApplication) {
        NativeSuiteNotificationRegistrar.refreshPermissionState(application: application)
        NativeSuiteNotificationRegistrar.scheduleProcessing()
    }

    // MARK: Ordinary APNs (NESS SUITE products, never PushKit)

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        NativeSuiteNotificationRegistrar.didRegisterForRemoteNotifications(deviceToken: deviceToken)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NativeSuiteNotificationRegistrar.didFailToRegisterForRemoteNotifications(error)
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        // Ignore malformed, expired or unknown service/event combinations. The
        // payload's copy is never trusted to alter routing or product identity.
        guard NativeSuiteNotificationRegistrar.allowsNotification(notification.request.content.userInfo),
              NativeSuiteNotificationContract.route(from: notification.request.content.userInfo) != nil else {
            completionHandler([])
            return
        }
        NativeSuiteNotificationRegistrar.acknowledge(
            userInfo: notification.request.content.userInfo, ackType: "received"
        )
        completionHandler([.banner, .list, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        defer { completionHandler() }
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier,
              NativeSuiteNotificationRegistrar.allowsNotification(response.notification.request.content.userInfo),
              let route = NativeSuiteNotificationContract.route(from: response.notification.request.content.userInfo) else {
            return
        }
        NativeSuiteNotificationRegistrar.acknowledge(
            userInfo: response.notification.request.content.userInfo, ackType: "opened"
        )
        DispatchQueue.main.async { [weak self] in
            (self?.window?.rootViewController as? NESSMainViewController)?.openNativeServiceNotification(route: route)
        }
    }
}

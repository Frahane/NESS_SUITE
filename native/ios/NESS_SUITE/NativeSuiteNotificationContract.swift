import Foundation

/// The only ordinary APNs payloads that may surface or navigate inside NESS SUITE.
/// Copy remains server-authored and generic; metadata is only a routing hint.
final class NativeSuiteNotificationContract {
    private static let routes: [String: (String, String)] = [
        "tempmail:new_message": ("/", "tempmail"),
        "burn:drop_accessed": ("/burn", "burn"),
        "pay:payment_received": ("/invoice", "pay"),
        "ssh:key_activated": ("/ssh-access", "ssh"),
        "ssh:license_activated": ("/ssh-access", "ssh"),
        "storage:object_created": ("/storage", "storage"),
        "wormhole:license_activated": ("/wormhole", "wormhole")
    ]

    static func service(from userInfo: [AnyHashable: Any], allowExpired: Bool = false) -> String? {
        let now = Int64(Date().timeIntervalSince1970)
        guard let payload = userInfo["ness"] as? [String: Any],
              payload["type"] as? String == "ness_suite_notification",
              let service = payload["service"] as? String,
              let eventType = payload["event_type"] as? String,
              let eventID = payload["event_id"] as? String,
              eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
              let expiryText = payload["expires_at"] as? String,
              let expiry = Int64(expiryText),
              expiry <= now + 7 * 86_400,
              (allowExpired || expiry > now),
              let entry = routes["\(service):\(eventType)"], entry.1 == service else {
            return nil
        }
        return service
    }

    static func route(from userInfo: [AnyHashable: Any]) -> String? {
        guard let service = service(from: userInfo),
              let payload = userInfo["ness"] as? [String: Any],
              let eventType = payload["event_type"] as? String else { return nil }
        return routes["\(service):\(eventType)"]?.0
    }

}

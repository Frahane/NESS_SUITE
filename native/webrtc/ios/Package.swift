// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "NESSNativeWebRTC",
    platforms: [.iOS(.v15)],
    products: [
        .library(name: "NESSNativeWebRTC", targets: ["NESSNativeWebRTC"])
    ],
    dependencies: [
        .package(url: "https://github.com/webrtc-sdk/Specs.git", exact: "150.7871.09")
    ],
    targets: [
        .target(
            name: "NESSNativeWebRTC",
            dependencies: [.product(name: "WebRTC", package: "specs")]
        )
    ]
)

import type { CapacitorConfig } from '@capacitor/cli';

/**
 * Native iPadOS wrapper (.ipa).
 *
 * The wrapper is a thin client: it ships the built UI (dist/) and talks to the ResearchOS
 * backend running on your Mac or PC over the local network or Tailscale. On first launch
 * the Connect screen asks for the desktop's URL and the PIN shown in Settings → iPad access.
 *
 *   npx cap add ios      # once: generates the ios/ Xcode project
 *   npm run cap:sync     # build + copy dist/ into ios/
 *   npm run cap:open     # open the Xcode project, then Product → Archive
 *
 * The desktop serves plain http on the local network, so after `cap add ios` add these keys
 * to ios/App/App/Info.plist (App Transport Security blocks LAN http by default):
 *
 *   NSAppTransportSecurity → NSAllowsLocalNetworking = YES
 *   NSLocalNetworkUsageDescription = "ResearchOS connects to the ResearchOS server on your computer."
 *
 * The web view's origin is capacitor://localhost, so the backend must allow that origin (CORS).
 */
const config: CapacitorConfig = {
  appId: 'app.researchos.client',
  appName: 'ResearchOS',
  webDir: 'dist',
  backgroundColor: '#0B161E',
  server: {
    // Android-only flag, kept so an Android build behaves the same; iOS uses the Info.plist
    // keys described above.
    cleartext: true,
    iosScheme: 'capacitor',
    allowNavigation: ['localhost', '127.0.0.1', '10.*', '172.*', '192.168.*', '100.*', '*.local', '*.ts.net'],
  },
  ios: {
    contentInset: 'never',
    backgroundColor: '#0B161E',
    scrollEnabled: false,
    allowsLinkPreview: false,
    preferredContentMode: 'desktop',
    limitsNavigationsToAppBoundDomains: false,
  },
};

export default config;

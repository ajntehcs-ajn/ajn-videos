// Short name under the home-screen icon ("AJN Videos"), while the full app
// name ("Video Downloader by AJN", from app.json) stays in Settings, app info and
// the install screen. Android cuts launcher labels at about 10 characters.
// Re-applied on every `expo prebuild`.
const { withAndroidManifest, withStringsXml, AndroidConfig } = require('expo/config-plugins');

const LABEL = 'AJN Videos';

module.exports = function withLauncherLabel(config) {
  config = withStringsXml(config, (cfg) => {
    cfg.modResults = AndroidConfig.Strings.setStringItem(
      [{ $: { name: 'launcher_name', translatable: 'false' }, _: LABEL }],
      cfg.modResults,
    );
    return cfg;
  });
  return withAndroidManifest(config, (cfg) => {
    const activity = AndroidConfig.Manifest.getMainActivityOrThrow(cfg.modResults);
    activity.$['android:label'] = '@string/launcher_name';
    return cfg;
  });
};

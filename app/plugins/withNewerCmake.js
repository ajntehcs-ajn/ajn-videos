// Windows fix: the ninja bundled with Android's CMake 3.22 can't handle paths
// over 260 characters, which this project's deep folder hits. CMake 3.31's
// ninja can (with Windows long paths enabled). Re-applied on every `expo prebuild`.
const { withAppBuildGradle } = require('expo/config-plugins');

const VERSION = '3.31.6';

module.exports = function withNewerCmake(config) {
  return withAppBuildGradle(config, (cfg) => {
    if (!cfg.modResults.contents.includes(`version "${VERSION}"`)) {
      cfg.modResults.contents = cfg.modResults.contents.replace(
        /\nandroid \{\n/,
        `\nandroid {\n    externalNativeBuild { cmake { version "${VERSION}" } }\n`,
      );
    }
    return cfg;
  });
};

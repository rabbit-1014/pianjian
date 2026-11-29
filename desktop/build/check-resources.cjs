'use strict';
const path = require('node:path');
const { discoverResources } = require('../electron/backend-lifecycle.cjs');
function checkResources(root = path.join(__dirname, '..')) {
  // Inspect without creating user directories or launching the backend.
  return discoverResources({ isPackaged: false, appPath: root, userData: path.join(root, 'unused-build-check') });
}
module.exports = { checkResources };
if (require.main === module) {
  try { checkResources(); console.log('Required runtime, service and production reader files are present.'); }
  catch (error) { console.error(`Cannot package: ${error.message}`); process.exitCode = 1; }
}

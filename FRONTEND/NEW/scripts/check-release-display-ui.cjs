/* Isolated visual regression entry point. The shared CDP harness intercepts
 * every API request, including Superuser preference saves. No production
 * session, history, UI configuration, or dataset is modified.
 *
 * Usage: TMPDIR=<release>/build-cache node scripts/check-release-display-ui.cjs http://127.0.0.1:3035
 * This verifies the web content after native desktop fit has established the
 * reference CSS viewport; it does not claim a native Windows DPI test.
 */
process.env.RELEASE_DISPLAY_QA_ONLY='1';
require('./check-shared-inspection-ui.cjs');

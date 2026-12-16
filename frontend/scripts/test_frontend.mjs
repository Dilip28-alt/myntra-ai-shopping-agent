import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');

function read(relPath) {
  return fs.readFileSync(path.join(frontendRoot, relPath), 'utf8');
}

// 1. Verify multi-store AuthPage portals & clear separation of New Store vs Invitation Join
const authPage = read('src/components/AuthPage.jsx');
assert.match(authPage, /Create a New Store/, 'AuthPage must offer "Create a New Store"');
assert.match(authPage, /Join Existing Store/, 'AuthPage must offer "Join Existing Store"');
assert.match(authPage, /api\.auth\.registerStore/, 'Create a New Store must call api.auth.registerStore');
assert.match(authPage, /api\.auth\.registerAdmin/, 'Join Existing Store must call api.auth.registerAdmin');
assert.match(authPage, /api\.auth\s*\.listStores/, 'Customer Register must load stores from api.auth.listStores');
assert.match(authPage, /store_name/, 'Create a New Store form must collect store_name');

// 2. Verify AdminDashboard displays Store identity + Inventory + Weekly Report "Send now"
const dashboard = read('src/components/AdminDashboard.jsx');
assert.match(dashboard, /user\?\.store_name/, 'AdminDashboard must display the store name');
assert.match(dashboard, /Store #\{user\.store_id\}/, 'AdminDashboard must display the store ID');
assert.match(dashboard, /Send now/, 'AdminDashboard must include Weekly Report "Send now" button');
assert.match(dashboard, /handleUpdateVariantStock/, 'AdminDashboard must support variant stock updates');
assert.match(dashboard, /api\.admin\.sendWeeklyReportNow/, 'Weekly Report must call sendWeeklyReportNow API');
assert.match(dashboard, /api\.admin\.runAbandonedCarts/, 'AdminDashboard must expose abandoned cart trigger');

// 3. Verify API client exposes multi-store + bonus endpoints and never hardcodes secrets
const client = read('src/api/client.js');
assert.match(client, /\/api\/auth\/store\/register/, 'client must call /api/auth/store/register');
assert.match(client, /\/api\/stores/, 'client must call /api/stores');
assert.match(client, /\/api\/admin\/weekly-report\/send-now/, 'client must call /api/admin/weekly-report/send-now');
assert.match(client, /\/api\/admin\/products\/\$\{productId\}\/variants\/\$\{variantId\}\/stock/, 'client must call variant stock PATCH');
assert.doesNotMatch(client, /dev-admin-key/i, 'client must never hardcode dev-admin-key');
assert.doesNotMatch(client, /AIzaSy/, 'client must never hardcode Google API keys');

// 4. Verify production build output exists
const distIndex = path.join(frontendRoot, 'dist', 'index.html');
assert.ok(fs.existsSync(distIndex), 'Production Vite build dist/index.html must exist');

console.log('[PASS] All frontend multi-store, bonus UI, security, and build checks passed (4/4).');

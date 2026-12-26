<?php
declare(strict_types=1);

/**
 * Unmark — cPanel API front controller.
 *
 * The same-origin UI calls these URLs (relative to /aiwatermark/):
 *   GET  api/meta      -> app + engine info used to fill the page
 *   POST api/inspect   -> {"file": "<base64>", "name": "notes.txt", "detect": false}
 *   POST api/clean     -> {"file": "<base64>", "name": "notes.txt", "options": {...}}
 *
 * .htaccess rewrites api/<name> to api.php?action=<name>.  This file only does
 * HTTP-level checks and forwards the raw JSON body to engine/bridge.py, which
 * imports the vendored upstream service and calls its own inspect/clean code.
 */

require __DIR__ . '/inc/bootstrap.php';

$method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? 'GET'));
$action = isset($_GET['action']) && is_string($_GET['action']) ? $_GET['action'] : '';

if (!unmark_host_allowed()) {
    unmark_json(403, ['ok' => false, 'error' => 'This app only answers requests for its own address.']);
}

if ($method === 'POST' && !unmark_origin_allowed()) {
    unmark_json(403, ['ok' => false, 'error' => 'Cross-site requests are not allowed.']);
}

if ($action === 'meta') {
    if ($method !== 'GET' && $method !== 'HEAD') {
        unmark_json(405, ['ok' => false, 'error' => 'Use GET for this endpoint.']);
    }
    $result = unmark_bridge('meta', '');
    unmark_send_bridge($result, true);
}

if ($action === 'inspect' || $action === 'clean') {
    if ($method !== 'POST') {
        unmark_json(405, ['ok' => false, 'error' => 'Use POST for this endpoint.']);
    }
    unmark_rate_limit_check();
    unmark_concurrency_acquire();
    $body = unmark_read_json_body();
    $result = unmark_bridge($action, $body);
    unmark_send_bridge($result, false);
}

unmark_json(404, ['ok' => false, 'error' => 'Not found.']);

<?php
declare(strict_types=1);

/**
 * Unmark cPanel backend helpers.
 *
 * PHP is the HTTP layer; the vendored upstream Python engine does the actual
 * inspection and cleaning.  Each API call runs engine/bridge.py as a short-lived
 * child process through proc_open (the host disables exec/shell_exec, but
 * proc_open is available).  No files are stored after the request finishes:
 * the upstream code works in temporary folders under storage/tmp and removes
 * them itself.
 */

const UNMARK_APP_NAME = 'Unmark';
const UNMARK_APP_VERSION = '1.0.0';
const UNMARK_MAX_INPUT_BYTES = 33554432;   // 32 MiB (uploaded file, decoded)
const UNMARK_MAX_BODY_BYTES = 50331648;    // 1.5 x input: same JSON/base64 envelope rule as the local gateway
const UNMARK_BRIDGE_TIMEOUT = 280;         // seconds; host max_execution_time is 300
const UNMARK_RATE_LIMIT_MAX = 60;          // API calls (inspect + clean) per IP ...
const UNMARK_RATE_LIMIT_WINDOW = 600;      // ... per this many seconds (10 minutes)
const UNMARK_MAX_CONCURRENT = 3;           // inspect/clean jobs running at once (flock slots)

error_reporting(E_ALL);
ini_set('display_errors', '0');            // never let a PHP warning corrupt JSON
ini_set('log_errors', '1');
@set_time_limit(UNMARK_BRIDGE_TIMEOUT + 10);

/** Application root (the folder that contains api.php, engine/, storage/, …). */
function unmark_root(): string
{
    return dirname(__DIR__);
}

/**
 * The Python interpreter used by the bridge.  On the cPanel host this is
 * CloudLinux's alt-python 3.12 (/opt/alt/python312/bin/python3.12, 3.12.16).
 * UNMARK_PYTHON is an override for local development only; no request can set it.
 */
function unmark_python(): string
{
    $override = getenv('UNMARK_PYTHON');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    foreach ([
        '/opt/alt/python312/bin/python3.12',
        '/opt/alt/python312/bin/python3',
        '/usr/local/bin/python3.12',
        '/usr/bin/python3',
    ] as $candidate) {
        if (is_executable($candidate)) {
            return $candidate;
        }
    }
    return '/opt/alt/python312/bin/python3.12';
}

/** Emit one JSON response and stop. */
function unmark_json(int $status, array $payload): never
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    header('Referrer-Policy: no-referrer');
    $json = json_encode(
        $payload,
        JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE
    );
    if ($json === false) {
        $json = '{"ok":false,"error":"The response could not be encoded."}';
    }
    echo $json;
    exit;
}

/**
 * Only answer requests addressed to this app's real hosts (plus loopback for
 * local PHP testing).  This is the DNS-rebinding backstop, mirroring the
 * local Python gateway's Host check.
 */
function unmark_host_allowed(): bool
{
    $host = strtolower(trim((string) ($_SERVER['HTTP_HOST'] ?? '')));
    if ($host === '') {
        return false;
    }
    if ($host[0] === '[') {
        $close = strpos($host, ']');
        $name = $close === false ? $host : substr($host, 0, $close + 1);
    } else {
        $colon = strpos($host, ':');
        $name = $colon === false ? $host : substr($host, 0, $colon);
    }
    return in_array(
        $name,
        ['sandgroper.net', 'www.sandgroper.net', '127.0.0.1', 'localhost', '[::1]', '::1'],
        true
    );
}

/**
 * A browser POST must come from the same origin.  Requests with no Origin
 * header (curl, server-side checks) are allowed; any Origin that is present
 * must name the same host as the request.
 */
function unmark_origin_allowed(): bool
{
    $origin = trim((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
    $host = strtolower(trim((string) ($_SERVER['HTTP_HOST'] ?? '')));
    if ($origin !== '') {
        $originHost = strtolower((string) parse_url($origin, PHP_URL_HOST));
        $requestHost = strtolower((string) parse_url('http://' . $host, PHP_URL_HOST));
        if ($originHost === '' || $requestHost === '' || $originHost !== $requestHost) {
            return false;
        }
    }
    $site = strtolower(trim((string) ($_SERVER['HTTP_SEC_FETCH_SITE'] ?? '')));
    if ($site !== '' && $site !== 'same-origin' && $site !== 'none') {
        return false;
    }
    return true;
}

/**
 * Simple fixed-window rate limit for the two heavy endpoints (inspect/clean).
 *
 * One small counter file per address in storage/ratelimit, named with a
 * keyed SHA-256 of the IP (random site salt), so no raw IP is written to it.
 * Counters cover a 10-minute window and idle files are removed after 20
 * minutes. Loopback is never limited (it is only local development traffic).
 *
 * The limiter fails open if storage is not writable: a broken counter must not
 * take the whole service down.
 */
function unmark_rate_limit_check(): void
{
    $ip = (string) ($_SERVER['REMOTE_ADDR'] ?? '');
    if ($ip === '' || $ip === '127.0.0.1' || $ip === '::1') {
        return;
    }

    $storage = unmark_root() . '/storage';
    $dir = $storage . '/ratelimit';
    if (!is_dir($dir) && !@mkdir($dir, 0755, true) && !is_dir($dir)) {
        return;
    }

    $salt = @file_get_contents($storage . '/ratelimit.salt');
    if (!is_string($salt) || strlen($salt) < 16) {
        $salt = bin2hex(random_bytes(16));
        @file_put_contents($storage . '/ratelimit.salt', $salt, LOCK_EX);
        @chmod($storage . '/ratelimit.salt', 0600);
    }

    $file = $dir . '/' . hash('sha256', $salt . '|' . $ip) . '.json';
    $handle = @fopen($file, 'c+');
    if (!is_resource($handle)) {
        return;
    }

    $now = time();
    $allowed = true;
    $retry = 0;
    if (@flock($handle, LOCK_EX)) {
        $raw = stream_get_contents($handle);
        $data = is_string($raw) && $raw !== '' ? json_decode($raw, true) : null;
        if (!is_array($data) || !isset($data['start'], $data['count'])
            || !is_int($data['start']) || !is_int($data['count'])
            || $now < $data['start'] || $now - $data['start'] >= UNMARK_RATE_LIMIT_WINDOW) {
            $data = ['start' => $now, 'count' => 0];
        }
        $data['count']++;
        if ($data['count'] > UNMARK_RATE_LIMIT_MAX) {
            $allowed = false;
            $retry = max(1, UNMARK_RATE_LIMIT_WINDOW - ($now - $data['start']));
        }
        rewind($handle);
        ftruncate($handle, 0);
        fwrite($handle, (string) json_encode($data));
        fflush($handle);
        flock($handle, LOCK_UN);
    }
    fclose($handle);

    if (!$allowed) {
        header('Retry-After: ' . $retry);
        unmark_json(429, [
            'ok' => false,
            'error' => 'Too many requests from this address. Please wait a few minutes and try again.',
        ]);
    }

    // Drop counters that have been idle for more than two windows.
    foreach ((array) glob($dir . '/*.json') as $old) {
        $modified = @filemtime($old);
        if (is_int($modified) && $modified < $now - (2 * UNMARK_RATE_LIMIT_WINDOW)) {
            @unlink($old);
        }
    }
}

/**
 * At most UNMARK_MAX_CONCURRENT inspect/clean jobs run at once.
 *
 * Each running job holds an exclusive non-blocking flock on one slot file in
 * storage/slots. The handle is kept in $GLOBALS until the request ends, when
 * PHP closes it and the lock is released automatically (also on a fatal
 * error). If no slot is free the answer is a 429 with Retry-After, not a
 * queue. Loopback (local development) and an unwritable storage folder fail open.
 */
function unmark_concurrency_acquire(): void
{
    $ip = (string) ($_SERVER['REMOTE_ADDR'] ?? '');
    if ($ip === '127.0.0.1' || $ip === '::1') {
        return;
    }
    $dir = unmark_root() . '/storage/slots';
    if (!is_dir($dir) && !@mkdir($dir, 0755, true) && !is_dir($dir)) {
        return;
    }
    for ($slot = 1; $slot <= UNMARK_MAX_CONCURRENT; $slot++) {
        $handle = @fopen($dir . '/slot-' . $slot . '.lock', 'c');
        if (is_resource($handle) && @flock($handle, LOCK_EX | LOCK_NB)) {
            $GLOBALS['unmark_slot_handle'] = $handle;
            return;
        }
        if (is_resource($handle)) {
            @fclose($handle);
        }
    }
    header('Retry-After: 5');
    unmark_json(429, [
        'ok' => false,
        'error' => 'The cleaner is busy right now. Please try again in a moment.',
    ]);
}

/**
 * Validate the request envelope and return the raw JSON body as a string.
 * The JSON itself is parsed in bridge.py, so large base64 payloads are not
 * decoded and re-encoded twice in PHP.
 */
function unmark_read_json_body(): string
{
    $contentType = strtolower(trim(explode(';', (string) ($_SERVER['CONTENT_TYPE'] ?? ''))[0]));
    if ($contentType !== 'application/json') {
        unmark_json(415, ['ok' => false, 'error' => 'Send JSON with Content-Type: application/json.']);
    }

    $declared = $_SERVER['CONTENT_LENGTH'] ?? $_SERVER['HTTP_CONTENT_LENGTH'] ?? '';
    if (is_string($declared) && $declared !== '' && ctype_digit($declared)
        && (int) $declared > UNMARK_MAX_BODY_BYTES) {
        unmark_json(413, ['ok' => false, 'error' => 'That file is too large. The limit is 32 MB.']);
    }

    $raw = file_get_contents('php://input');
    if ($raw === false) {
        unmark_json(400, ['ok' => false, 'error' => 'The request body could not be read.']);
    }
    if (strlen($raw) > UNMARK_MAX_BODY_BYTES) {
        unmark_json(413, ['ok' => false, 'error' => 'That file is too large. The limit is 32 MB.']);
    }
    if ($raw === '') {
        unmark_json(400, ['ok' => false, 'error' => 'The request body is empty.']);
    }
    return $raw;
}

/**
 * Run engine/bridge.py with an action and optional stdin, return
 * ['status' => int, 'payload' => array].  stdout is read as JSON; stderr goes
 * to the PHP error log (the bridge writes tracebacks there, never to stdout).
 */
function unmark_bridge(string $action, string $stdin): array
{
    $bridge = unmark_root() . '/engine/bridge.py';
    if (!is_file($bridge)) {
        return ['status' => 500, 'payload' => ['ok' => false, 'error' => 'The cleaning engine is not installed on this server.']];
    }
    $python = unmark_python();
    $pythonUsable = is_executable($python) || (PHP_OS_FAMILY === 'Windows' && is_file($python));
    if (!$pythonUsable) {
        return ['status' => 500, 'payload' => ['ok' => false, 'error' => 'Python 3.12 was not found on this server.']];
    }

    $descriptors = [
        0 => ['pipe', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];
    $pipes = [];
    $process = @proc_open(
        [$python, '-u', $bridge, $action],
        $descriptors,
        $pipes,
        unmark_root(),
        null
    );
    if (!is_resource($process)) {
        return ['status' => 502, 'payload' => ['ok' => false, 'error' => 'The cleaning engine could not start.']];
    }

    $deadline = microtime(true) + UNMARK_BRIDGE_TIMEOUT;
    $timedOut = false;

    // Send the stdin body in chunks.  The bridge reads all of stdin before it
    // writes anything, so this cannot deadlock with the stdout pipe.
    $offset = 0;
    $stdinLength = strlen($stdin);
    while ($offset < $stdinLength) {
        if (microtime(true) > $deadline) {
            $timedOut = true;
            break;
        }
        $written = @fwrite($pipes[0], substr($stdin, $offset, 65536));
        if ($written === false || $written === 0) {
            break;
        }
        $offset += $written;
    }
    fclose($pipes[0]);

    stream_set_blocking($pipes[1], false);
    stream_set_blocking($pipes[2], false);

    $stdout = '';
    $stderr = '';
    $open = [1 => $pipes[1], 2 => $pipes[2]];

    while ($open && !$timedOut) {
        if (microtime(true) > $deadline) {
            $timedOut = true;
            break;
        }
        $read = array_values($open);
        $write = null;
        $except = null;
        $ready = @stream_select($read, $write, $except, 1);
        if ($ready === false) {
            break;
        }
        foreach ($read as $stream) {
            $key = array_search($stream, $open, true);
            if ($key === false) {
                continue;
            }
            $chunk = fread($stream, 65536);
            if ($chunk === '' || $chunk === false) {
                if (feof($stream)) {
                    fclose($stream);
                    unset($open[$key]);
                }
                continue;
            }
            if ($key === 1) {
                $stdout .= $chunk;
            } else {
                $stderr .= $chunk;
            }
        }
        if ($ready === 0) {
            $status = proc_get_status($process);
            if (!$status['running']) {
                foreach ($open as $key => $stream) {
                    $rest = stream_get_contents($stream);
                    if (is_string($rest) && $rest !== '') {
                        if ($key === 1) {
                            $stdout .= $rest;
                        } else {
                            $stderr .= $rest;
                        }
                    }
                    fclose($stream);
                }
                $open = [];
            }
        }
    }

    foreach ($open as $key => $stream) {
        $rest = stream_get_contents($stream);
        if (is_string($rest) && $rest !== '') {
            if ($key === 1) {
                $stdout .= $rest;
            } else {
                $stderr .= $rest;
            }
        }
        fclose($stream);
    }
    if ($timedOut) {
        @proc_terminate($process);
    }
    $exitCode = proc_close($process);

    if ($stderr !== '') {
        error_log('[unmark bridge ' . $action . ' exit ' . $exitCode . '] ' . substr($stderr, 0, 6000));
    }
    if ($timedOut) {
        return ['status' => 504, 'payload' => ['ok' => false, 'error' => 'The cleaning engine took too long to answer. The file may be very large or complex.']];
    }

    $decoded = json_decode($stdout, true);
    if (!is_array($decoded)) {
        error_log('[unmark bridge ' . $action . '] non-JSON stdout (exit ' . $exitCode . '): ' . substr($stdout, 0, 800));
        return ['status' => 502, 'payload' => ['ok' => false, 'error' => 'The cleaning engine returned an unexpected response.']];
    }

    $status = 400;
    if (isset($decoded['status']) && is_int($decoded['status'])) {
        $status = $decoded['status'];
    } elseif (($decoded['ok'] ?? false) === true) {
        $status = 200;
    }
    unset($decoded['status']);
    if ($status < 200 || $status > 599) {
        $status = 502;
    }
    return ['status' => $status, 'payload' => $decoded];
}

/** Send a bridge result to the browser, adding the webapp-only fields to meta. */
function unmark_send_bridge(array $result, bool $meta): never
{
    $status = (int) $result['status'];
    $payload = $result['payload'];
    if ($meta) {
        $payload['hosted'] = true;
        $payload['limits'] = ['maxInputBytes' => UNMARK_MAX_INPUT_BYTES];
    }
    if (($payload['ok'] ?? false) !== true && !isset($payload['error'])) {
        $payload['error'] = 'The request failed.';
    }
    unmark_json($status, $payload);
}

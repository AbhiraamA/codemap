<?php
// The recorder loaded into PHP programs. When PHP asks for one of your files, it's given the copy with recording added;
// your files stay as they are, and so do __DIR__, __FILE__ and anything the program reads or writes.
// Writes one line of JSON per thing that happens, in the same format as
// every other recorder (see live/feed.py).
final class CodemapRecorder {
    const BURST = 25;                                  // full detail for this many calls per route, every tenth of a second
    const SECRET = '/pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id/i';
    private static $out = null, $dir, $told = [], $used = [], $calls = 0, $window = 0.0, $slow = 0.0, $stack = [];
    private static $top = null;
    private $fn, $call, $at;

    private static function put(array $what): void { fwrite(self::$out, json_encode($what, JSON_INVALID_UTF8_SUBSTITUTE | JSON_UNESCAPED_UNICODE) . "\n"); }
    private static function begin(): void {
        self::$dir = getenv('CODEMAP_LIVE') ?: '';
        self::$out = self::$dir ? @fopen(self::$dir . '/' . getmypid() . '.log', 'a') : false;      // the built-in web server starts over for each request
        if (!self::$out) return;
        self::$calls = (int) (microtime(true) * 1000) % 1000000000 * 1000;
        $name = getenv('CODEMAP_NAME') ?: 'php';
        if (!fstat(self::$out)['size']) self::put(['hello', getmypid(), function_exists('posix_getppid') ? posix_getppid() : 0, 'PHP', $name]);
        register_shutdown_function(function () { self::$top = null; self::$window = 0; self::tick(microtime(true)); });
    }
    private static function tick(float $t): void {
        if ($t - self::$window < 0.1) return;
        self::$window = $t;
        foreach (self::$used as $k => $n) if ($n > self::BURST) { [$a, $b] = explode('>', $k); self::put(['count', (int) $a, (int) $b, $n - self::BURST]); }
        self::$used = [];
        self::$slow = (float) @file_get_contents(self::$dir . '/speed');
    }
    private static function pause(): void { if (self::$slow > 0) usleep((int) (self::$slow * 1e6)); }

    /** Kept in a variable by each function. PHP destroys it when the function ends, which is how we know. */
    public static function in(int $id, string $file, int $line, string $name, array $args): self {
        if (self::$out === null) self::begin();
        $me = new self;
        $me->fn = $id; $me->call = null;
        $top = end(self::$stack) ?: null;
        $by = $top ? $top[0] : -1;
        self::$stack[] = [$id, null]; $me->at = array_key_last(self::$stack);
        if (!self::$out) return $me;
        $t = microtime(true);
        self::tick($t);
        if (!isset(self::$told[$id])) { self::$told[$id] = true; self::put(['fn', $id, $file, $line, $name]); }
        $k = "$by>$id";
        self::$used[$k] = (self::$used[$k] ?? 0) + 1;
        if (self::$used[$k] <= self::BURST || self::$slow > 0) {
            $me->call = ++self::$calls;
            self::$stack[$me->at][1] = $me->call;
            $given = [];
            foreach (array_slice($args, 0, 5) as $n => $v) $given[] = "$n=" . (preg_match(self::SECRET, $n) ? '•••' : self::brief($v));
            $request = $by === -1 && isset($_SERVER['REQUEST_METHOD']) && !$given ? $_SERVER['REQUEST_METHOD'] . ' ' . strtok($_SERVER['REQUEST_URI'] ?? '', '?') : '';
            self::put(['step', 'calls', $me->call, $id, $top[1] ?? null, $by, $t, 'MainThread', $request . implode(', ', $given)]);
            self::pause();
        }
        return $me;
    }
    public function __destruct() {
        while (self::$stack && array_key_last(self::$stack) >= $this->at) array_pop(self::$stack);
        if ($this->call !== null) { self::put(['step', 'gives back', $this->call, $this->fn, null, -1, microtime(true), '', '']); self::pause(); }
    }
    /** The code outside any function, which is where a page or script starts. */
    public static function top(array $files): bool {
        $f = $files[realpath($_SERVER['SCRIPT_FILENAME'] ?? '') ?: ''] ?? null;
        if ($f) self::$top = self::in($f[1], $f[2], 1, 'loads ' . $f[2], []);
        return $f && $f[3];
    }
    private static function brief($v, bool $deep = true): string {
        if (is_string($v)) return json_encode(mb_strlen($v) > 28 ? mb_substr($v, 0, 27) . '…' : $v, JSON_INVALID_UTF8_SUBSTITUTE | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        if (is_null($v) || is_scalar($v)) return var_export($v, true);
        if (is_array($v)) {
            if (!$v) return '[]';
            if (!$deep) return '[' . count($v) . ' items]';
            $some = [];
            foreach (array_slice($v, 0, 3, true) as $k => $x) $some[] = (is_int($k) ? '' : "$k: ") . (preg_match(self::SECRET, (string) $k) ? '•••' : self::brief($x, false));
            return '[' . implode(', ', $some) . (count($v) > 3 ? ', … ' . count($v) . ' in all' : '') . ']';
        }
        return is_object($v) ? (new ReflectionClass($v))->getShortName() : gettype($v);
    }
}

/** Hands PHP the copy when it includes a file. Everything else goes straight to the real file system. */
final class CodemapFiles {
    public static $files = [];
    public $context;
    private $h, $list;

    public static function on(): void { @stream_wrapper_unregister('file'); stream_wrapper_register('file', self::class); }
    private static function real(callable $f, ...$args) { stream_wrapper_restore('file'); try { return $f(...$args); } finally { self::on(); } }
    private function with(array $args): array { if ($this->context) $args[] = $this->context; return $args; }

    public function stream_open($path, $mode, $options, &$opened): bool {
        $including = ($options & 128) && $mode === 'rb';
        return self::real(function () use ($path, $mode, $options, &$opened, $including) {
            $p = strncmp($path, 'file://', 7) ? $path : substr($path, 7);
            if ($including && ($f = self::$files[realpath($p) ?: ''] ?? null)) { $opened = realpath($p); $p = $f[0]; }
            $quiet = !($options & STREAM_REPORT_ERRORS);
            $use = (bool) ($options & STREAM_USE_PATH);
            $this->h = $quiet ? ($this->context ? @fopen($p, $mode, $use, $this->context) : @fopen($p, $mode, $use)) : ($this->context ? fopen($p, $mode, $use, $this->context) : fopen($p, $mode, $use));
            return (bool) $this->h;
        });
    }
    public function stream_read($n) { return fread($this->h, $n); }
    public function stream_write($d) { return fwrite($this->h, $d); }
    public function stream_tell() { return ftell($this->h); }
    public function stream_eof() { return feof($this->h); }
    public function stream_seek($o, $w) { return fseek($this->h, $o, $w) === 0; }
    public function stream_flush() { return fflush($this->h); }
    public function stream_close() { fclose($this->h); }
    public function stream_stat() { return fstat($this->h); }
    public function stream_lock($op) { return $op ? flock($this->h, $op) : true; }
    public function stream_truncate($n) { return ftruncate($this->h, $n); }
    public function stream_cast($as) { return $this->h; }
    public function stream_set_option($o, $a, $b) {
        if ($o === STREAM_OPTION_BLOCKING) return stream_set_blocking($this->h, (bool) $a);
        if ($o === STREAM_OPTION_READ_TIMEOUT) return stream_set_timeout($this->h, $a, $b);
        if ($o === STREAM_OPTION_WRITE_BUFFER) return stream_set_write_buffer($this->h, $b ?? 0) === 0;
        return false;
    }
    public function stream_metadata($p, $o, $v) {
        return self::real(function () use ($p, $o, $v) {
            switch ($o) {
                case STREAM_META_TOUCH: return $v ? touch($p, ...$v) : touch($p);
                case STREAM_META_OWNER: case STREAM_META_OWNER_NAME: return chown($p, $v);
                case STREAM_META_GROUP: case STREAM_META_GROUP_NAME: return chgrp($p, $v);
                case STREAM_META_ACCESS: return chmod($p, $v);
            }
            return false;
        });
    }
    public function url_stat($p, $flags) {
        return self::real(fn() => $flags & STREAM_URL_STAT_LINK ? @lstat($p) : ($flags & STREAM_URL_STAT_QUIET ? @stat($p) : stat($p)));
    }
    public function unlink($p) { return self::real('unlink', ...$this->with([$p])); }
    public function rename($a, $b) { return self::real('rename', ...$this->with([$a, $b])); }
    public function mkdir($p, $m, $o) { return self::real('mkdir', ...$this->with([$p, $m, (bool) ($o & STREAM_MKDIR_RECURSIVE)])); }
    public function rmdir($p, $o) { return self::real('rmdir', ...$this->with([$p])); }
    public function dir_opendir($p, $o) { return (bool) ($this->list = self::real('opendir', ...$this->with([$p]))); }
    public function dir_readdir() { return readdir($this->list); }
    public function dir_rewinddir() { rewinddir($this->list); return true; }
    public function dir_closedir() { closedir($this->list); return true; }
}

if (getenv('CODEMAP_LIVE') && ($codemap__files = @json_decode((string) @file_get_contents((string) getenv('CODEMAP_PHP')), true))) {
    CodemapFiles::$files = $codemap__files;
    CodemapFiles::on();
    if (CodemapRecorder::top($codemap__files)) {        // PHP already opened the first file itself, so load it again our way
        unset($codemap__files);
        require realpath($_SERVER['SCRIPT_FILENAME']);
        exit;
    }
}
unset($codemap__files);

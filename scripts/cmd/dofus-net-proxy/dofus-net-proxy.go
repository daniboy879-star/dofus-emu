package main

import (
	"bufio"
	"bytes"
	"cmp"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"maps"
	"mime"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	xproxy "golang.org/x/net/proxy"
	"golang.org/x/sync/errgroup"
	"golang.org/x/sync/singleflight"
	"golang.org/x/time/rate"
)

var (
	bufPool              = sync.Pool{New: func() any { return make([]byte, 32*1024) }}
	upstreamFallbackOnce sync.Once
	virtualHostRewriteOnce sync.Once
	loginHost            = func() string { if v := os.Getenv("DOFUS_LOGIN_HOST"); v != "" { return v }; return "dt-proxy-production-login.ankama-games.com" }()
	ipLookupURL          = func() string { if v := os.Getenv("DOFUS_IP_LOOKUP_URL"); v != "" { return v }; return "http://ip-api.com/json/?fields=status,message,country,city,isp,org,as,query,mobile,proxy,hosting" }()
	reHeadOpen           = regexp.MustCompile(`(?i)<head[^>]*>`)
	reHeadClose          = regexp.MustCompile(`(?i)</head>`)
	reHtmlOpen           = regexp.MustCompile(`(?i)<html[^>]*>`)
	reOsVer              = regexp.MustCompile(`Android\s+([0-9.]+)`)
	reBuildId            = regexp.MustCompile(`Build/([^\s;)]+)`)
	tunnelEstablished    = []byte("HTTP/1.1 200 Connection Established\r\n\r\n")
	assetProxyCursor     uint32

	stripReqHeaders = []string{
		"Proxy-Connection", "Proxy-Authenticate", "Proxy-Authorization",
		"Via", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
		"Forwarded", "X-Real-IP", "Client-IP", "X-Requested-With",
	}
	hopReqHeaders = headerSet(append(slices.Clone(stripReqHeaders),
		"Connection", "Keep-Alive", "Te", "Trailers", "Transfer-Encoding", "Upgrade")...)
	hopRespHeaders = headerSet(
		"Connection", "Keep-Alive", "Proxy-Authenticate", "Proxy-Authorization",
		"Te", "Trailers", "Transfer-Encoding", "Upgrade",
		"Content-Security-Policy", "Content-Security-Policy-Report-Only",
	)
	extMimeMap = map[string]string{
		".wasm": "application/wasm", ".json": "application/json; charset=utf-8",
		".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
		".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".js": "application/javascript; charset=utf-8",
		".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
	}
	reMapJSONPath = regexp.MustCompile(`/maps/(\d+)\.json$`)
	reMapHeader   = regexp.MustCompile(`^\{"id":(\d+),"topNeighbourId":(-?\d+),"bottomNeighbourId":(-?\d+),"leftNeighbourId":(-?\d+),"rightNeighbourId":(-?\d+)`)
	reAtlasEntry  = regexp.MustCompile(`"(\d+)":\{([^{}]*)\}`)
)

const (
	warmMaxDests         = 6
	prefetchMapJSONReadMax int64 = 4 << 20
	prefetchNegativeTTL       = 10 * time.Minute
	exitCooldown              = 90 * time.Second
	assetCacheTTL             = 7 * 24 * time.Hour
	prefetchCooldown          = 20 * time.Second
	prefetchQueueSize         = 1024
	prefetchMaxTilesPerMap    = 600
	gameIdleWindow            = 60 * time.Second
	firstByteProveTimeout     = 5 * time.Second
	firstClientPayloadWait    = 3 * time.Second
	pinDeadCooldown           = 30 * time.Second
)

func headerSet(keys ...string) map[string]struct{} {
	m := make(map[string]struct{}, len(keys))
	for _, k := range keys {
		m[http.CanonicalHeaderKey(k)] = struct{}{}
	}
	return m
}

type closeWriter interface{ CloseWrite() error }

type BufferedConn struct {
	io.Reader
	net.Conn
}

func (b *BufferedConn) Read(p []byte) (int, error) { return b.Reader.Read(p) }

type ConnDialer struct{ net.Conn }

func (d ConnDialer) Dial(_, _ string) (net.Conn, error) { return d.Conn, nil }

type GameTunnel struct {
	LastActivity atomic.Int64
	LastReceived atomic.Int64
}

func (g *GameTunnel) Touch() { g.LastActivity.Store(time.Now().UnixNano()) }

func (g *GameTunnel) TouchReceived() {
	now := time.Now().UnixNano()
	g.LastActivity.Store(now)
	g.LastReceived.Store(now)
}

func (g *GameTunnel) ReceivedSince(cutoff int64) bool {
	return g.LastReceived.Load() >= cutoff
}

type ActivityWriter struct {
	W     io.Writer
	Touch func()
}

func (a ActivityWriter) Write(b []byte) (int, error) {
	n, err := a.W.Write(b)
	if n > 0 && a.Touch != nil {
		a.Touch()
	}
	return n, err
}

type Prelude struct {
	ToServer []byte
	ToClient []byte
}

type ProxyTelemetry struct {
	mu            sync.RWMutex
	lastRTTMs     float64
	lastRTTTime   time.Time
	rttHistory    [32]float64
	rttCount      int
	rttPos        int
	connsTotal    uint64
	connsFailed   uint64
	bytesSent     uint64
	bytesRecv     uint64
	connsActive   int64
}

func (t *ProxyTelemetry) recordDial(rttMs float64, err error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.connsTotal++
	if err != nil {
		t.connsFailed++
		return
	}
	t.connsActive++
	t.lastRTTMs, t.lastRTTTime = rttMs, time.Now()
	t.rttHistory[t.rttPos] = rttMs
	t.rttPos = (t.rttPos + 1) % len(t.rttHistory)
	if t.rttCount < len(t.rttHistory) {
		t.rttCount++
	}
}

func (t *ProxyTelemetry) recordClose(sent, recv int64) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.connsActive > 0 {
		t.connsActive--
	}
	if sent > 0 {
		t.bytesSent += uint64(sent)
	}
	if recv > 0 {
		t.bytesRecv += uint64(recv)
	}
}

type TelemetrySnapshot struct {
	lastRTTMs   float64
	avgRTTMs    float64
	connsTotal  uint64
	connsFailed uint64
	bytesSent   uint64
	bytesRecv   uint64
	connsActive int64
}

func (t *ProxyTelemetry) snapshot() TelemetrySnapshot {
	t.mu.RLock()
	defer t.mu.RUnlock()
	avg := 0.0
	if t.rttCount > 0 {
		sum := 0.0
		for i := 1; i <= t.rttCount; i++ {
			sum += t.rttHistory[(t.rttPos-i+len(t.rttHistory))%len(t.rttHistory)]
		}
		avg = sum / float64(t.rttCount)
	}
	return TelemetrySnapshot{
		lastRTTMs: t.lastRTTMs, avgRTTMs: avg,
		connsTotal: t.connsTotal, connsActive: t.connsActive, connsFailed: t.connsFailed,
		bytesSent: t.bytesSent, bytesRecv: t.bytesRecv,
	}
}

type hopProbe struct {
	ok      bool
	latency time.Duration
	checked time.Time
}

type PatchOp struct {
	Op    string `json:"op"`
	Path  string `json:"path"`
	Value any    `json:"value"`
}

type Rule struct {
	Match       string    `json:"match"`
	Action      string    `json:"action"`
	Status      int       `json:"status"`
	File        string    `json:"file"`
	ContentType string    `json:"contentType"`
	Patch       []PatchOp `json:"patch"`
	Find        string    `json:"find"`
	Replace     string    `json:"replace"`
}

type Loaded struct {
	Rules []Rule
	Regex []*regexp.Regexp
	Mod   time.Time
}

type ProxyServer struct {
	resolver                *Resolver
	upstreamURL, lastGood, exitURL *url.URL
	upstreams               []*url.URL
	upstreamMu, exitMu, hopMu, destMu sync.Mutex
	pinMu                   sync.Mutex
	pinDeadMu               sync.Mutex
	pinDead                 map[string]time.Time
	gameMu                  sync.Mutex
	gameConns               map[*GameTunnel]struct{}
	prefetchMu, prefetchLogMu, modsMu sync.Mutex
	exitBlockedUntil, modsChecked, modsRulesMod time.Time
	cacheHits, cacheMisses uint64
	ticks, port             int
	prefetchRadius, prefetchTilesDepth, prefetchWorkers int
	hopIdx                  map[string]hopProbe
	hopIdxPath, cacheDir, authToken, modsDir string
	serial, uuid, model, manufacturer, ua, dalvikUA string
	osVer, buildId, glVendor, glRenderer string
	maxTextureSize, referer, refererRoot string
	hopDirty, quiet, allowDirect, prefetch, mirrorBuilt bool
	dests []string
	disguiseOnce sync.Once
	cachedDisguise string
	disguiseBytes []byte
	client       *http.Client
	telemetry    ProxyTelemetry
	prefetchPool *PrefetchPool
	prefetchSeen map[int64]time.Time
	reqLogFile, prefetchLogFile *os.File
	reqLogSize, reqLogRotateAt, clientInflight int64
	mirrorIndex map[string]struct{}
	warmSF singleflight.Group
	neg *NegativeCache
	modsRules []Rule
	modsRes []*regexp.Regexp
}

type NegativeCache struct {
	mu    sync.Mutex
	ttl   time.Duration
	items map[string]entry
}

type entry struct {
	status int
	at     time.Time
}

func NewNegativeCache(ttl time.Duration) *NegativeCache {
	if ttl <= 0 {
		ttl = 10 * time.Minute
	}
	return &NegativeCache{ttl: ttl, items: make(map[string]entry)}
}

func (n *NegativeCache) Hit(target string) (int, bool) {
	if n == nil {
		return 0, false
	}
	n.mu.Lock()
	defer n.mu.Unlock()
	e, ok := n.items[target]
	if !ok {
		return 0, false
	}
	if time.Since(e.at) > n.ttl {
		delete(n.items, target)
		return 0, false
	}
	return e.status, true
}

func (n *NegativeCache) Store(target string, status int) {
	if n == nil || (status != 403 && status != 404) {
		return
	}
	now := time.Now()
	n.mu.Lock()
	defer n.mu.Unlock()
	if len(n.items) > 4096 {
		for k, v := range n.items {
			if now.Sub(v.at) > n.ttl {
				delete(n.items, k)
			}
		}
		if len(n.items) > 4096 {
			clear(n.items)
		}
	}
	n.items[target] = entry{status: status, at: now}
}

func (n *NegativeCache) Clear(target string) {
	if n == nil {
		return
	}
	n.mu.Lock()
	delete(n.items, target)
	n.mu.Unlock()
}

type Job struct {
	Target string
	ID     int64
	Depth  int
}

type PrefetchPool struct {
	highQ    chan Job
	specQ    chan Job
	workers  int
	limit    *rate.Limiter
	fn       func(context.Context, Job)
	ctx      context.Context
	cancel   context.CancelFunc
	started  sync.Once
	closed   sync.Once
	wg       sync.WaitGroup
	mu      sync.Mutex
	inflight map[[2]interface{}]struct{}
}

func NewPrefetchPool(workers, queue int, perSecond float64, fn func(context.Context, Job)) *PrefetchPool {
	if workers < 1 {
		workers = 1
	}
	if workers > 4 {
		workers = 4
	}
	if queue < 1 {
		queue = 256
	}
	if perSecond <= 0 {
		perSecond = 8
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &PrefetchPool{
		highQ:    make(chan Job, queue),
		specQ:    make(chan Job, queue),
		workers:  workers,
		limit:    rate.NewLimiter(rate.Limit(perSecond), 1),
		fn:       fn,
		ctx:      ctx,
		cancel:   cancel,
		inflight: make(map[[2]interface{}]struct{}),
	}
}

func (p *PrefetchPool) Start() {
	p.started.Do(func() {
		for i := 0; i < p.workers; i++ {
			go p.worker()
		}
	})
}

func (p *PrefetchPool) key(j Job) [2]interface{} {
	return [2]interface{}{j.Target, j.ID}
}

func (p *PrefetchPool) Submit(j Job) bool {
	if p == nil || p.fn == nil {
		return false
	}
	p.Start()
	p.mu.Lock()
	if _, seen := p.inflight[p.key(j)]; seen {
		p.mu.Unlock()
		return false
	}
	p.inflight[p.key(j)] = struct{}{}
	p.mu.Unlock()
	select {
	case p.highQ <- j:
		return true
	default:
	}
	select {
	case p.specQ <- j:
		return true
	default:
	}
	p.mu.Lock()
	delete(p.inflight, p.key(j))
	p.mu.Unlock()
	return false
}

func (p *PrefetchPool) worker() {
	for {
		select {
		case <-p.ctx.Done():
			return
		default:
		}
		var j Job
		var ok bool
		select {
		case j, ok = <-p.highQ:
		default:
			select {
			case j, ok = <-p.specQ:
			default:
				select {
				case <-p.ctx.Done():
					return
				case j, ok = <-p.highQ:
				case j, ok = <-p.specQ:
				}
			}
		}
		if !ok {
			return
		}
		p.mu.Lock()
		delete(p.inflight, p.key(j))
		p.mu.Unlock()
		p.wg.Add(1)
		runtime.Gosched()
		if err := p.limit.Wait(p.ctx); err != nil {
			p.wg.Done()
			return
		}
		p.fn(p.ctx, j)
		p.wg.Done()
	}
}

func (p *PrefetchPool) Close() {
	if p == nil {
		return
	}
	p.closed.Do(func() {
		p.cancel()
		close(p.highQ)
		close(p.specQ)
		p.wg.Wait()
	})
}

func (p *PrefetchPool) Wait(d time.Duration) {
	if p == nil {
		return
	}
	deadline := time.Now().Add(d)
	for time.Now().Before(deadline) {
		p.mu.Lock()
		remaining := len(p.inflight)
		p.mu.Unlock()
		if remaining == 0 && len(p.highQ) == 0 && len(p.specQ) == 0 {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
}

type Resolver struct {
	mu          sync.RWMutex
	cache       map[string]CacheEntry
	inflight    map[string]*lookupCall
	sf          singleflight.Group
	rr          uint64
	ttl         time.Duration
	negativeTTL time.Duration
	customDNS   string
	netResolve  *net.Resolver
}

type CacheEntry struct {
	IPs       []net.IP
	ExpiresAt time.Time
	StaleAt   time.Time
	Negative  bool
}

type lookupCall struct {
	wg  sync.WaitGroup
	ips []net.IP
	err error
}

func NewResolver(customDNS string, ttl time.Duration) *Resolver {
	return NewResolverWithNegTTL(customDNS, ttl, 30*time.Second)
}

func NewResolverWithNegTTL(customDNS string, ttl, negativeTTL time.Duration) *Resolver {
	r := &Resolver{
		cache:       make(map[string]CacheEntry, 128),
		inflight:    make(map[string]*lookupCall),
		ttl:         ttl,
		negativeTTL: negativeTTL,
		customDNS:   customDNS,
		netResolve:  net.DefaultResolver,
	}
	if customDNS != "" {
		customDNS = ensureHostPort(customDNS, "53")
		d := net.Dialer{Timeout: 3 * time.Second}
		r.netResolve = &net.Resolver{
			PreferGo: true,
			Dial: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return d.DialContext(ctx, "udp", customDNS)
			},
		}
	}
	return r
}

func (r *Resolver) pickIP(ips []net.IP) []net.IP {
	if len(ips) <= 1 {
		return slices.Clone(ips)
	}
	r.mu.Lock()
	idx := r.rr % uint64(len(ips))
	r.rr++
	r.mu.Unlock()
	return []net.IP{ips[idx]}
}

func (r *Resolver) Lookup(ctx context.Context, host string) ([]net.IP, error) {
	if h, _, err := net.SplitHostPort(host); err == nil {
		host = h
	}
	if ip := net.ParseIP(host); ip != nil {
		return []net.IP{ip}, nil
	}
	now := time.Now()
	r.mu.RLock()
	entry, found := r.cache[host]
	r.mu.RUnlock()
	if found && now.Before(entry.ExpiresAt) {
		if now.Before(entry.StaleAt) {
			return r.pickIP(entry.IPs), nil
		}
		if !entry.Negative {
			go r.refreshInBackground(ctx, host)
		}
		return r.pickIP(entry.IPs), nil
	}
	v, err, _ := r.sf.Do(host, func() (any, error) {
		ips, err := r.netResolve.LookupIP(ctx, "ip4", host)
		if err != nil && r.netResolve != net.DefaultResolver {
			ips, err = net.DefaultResolver.LookupIP(ctx, "ip4", host)
		}
		r.mu.Lock()
		defer r.mu.Unlock()
		if len(r.cache) >= 1024 {
			maps.DeleteFunc(r.cache, func(_ string, e CacheEntry) bool { return now.After(e.ExpiresAt) })
			if len(r.cache) >= 1024 {
				clear(r.cache)
			}
		}
		if err == nil {
			staleAt := time.Duration(float64(r.ttl) * 0.8)
			r.cache[host] = CacheEntry{IPs: ips, ExpiresAt: now.Add(r.ttl), StaleAt: now.Add(staleAt)}
		} else {
			r.cache[host] = CacheEntry{Negative: true, ExpiresAt: now.Add(r.negativeTTL), StaleAt: now.Add(r.negativeTTL)}
		}
		return ips, err
	})
	if err != nil {
		return nil, err
	}
	return r.pickIP(v.([]net.IP)), nil
}

func (r *Resolver) refreshInBackground(ctx context.Context, host string) {
	ips, err := r.netResolve.LookupIP(ctx, "ip4", host)
	if err != nil && r.netResolve != net.DefaultResolver {
		ips, err = net.DefaultResolver.LookupIP(ctx, "ip4", host)
	}
	now := time.Now()
	r.mu.Lock()
	defer r.mu.Unlock()
	if err == nil {
		staleAt := time.Duration(float64(r.ttl) * 0.8)
		r.cache[host] = CacheEntry{IPs: ips, ExpiresAt: now.Add(r.ttl), StaleAt: now.Add(staleAt)}
	} else {
		r.cache[host] = CacheEntry{Negative: true, ExpiresAt: now.Add(r.negativeTTL), StaleAt: now.Add(r.negativeTTL)}
	}
}

func (r *Resolver) ResolveAddr(ctx context.Context, addr, defPort string) string {
	host, portStr, err := net.SplitHostPort(addr)
	if err != nil {
		host, portStr = addr, defPort
	}
	if r != nil {
		if ips, err := r.Lookup(ctx, host); err == nil && len(ips) > 0 {
			return net.JoinHostPort(ips[0].String(), portStr)
		}
	}
	return addr
}

func ensureHostPort(addr, defPort string) string {
	if !strings.Contains(addr, ":") {
		return addr + ":" + defPort
	}
	return addr
}

func stripWebViewTokens(ua string) string {
	var b strings.Builder
	b.Grow(len(ua))
	for i := 0; i < len(ua); {
		if ua[i] == ';' {
			j := i + 1
			for j < len(ua) && (ua[j] == ' ' || ua[j] == '\t') {
				j++
			}
			if j+1 < len(ua) && (ua[j]|0x20) == 'w' && (ua[j+1]|0x20) == 'v' && !isTokenCharUA(ua, j+2) {
				i = j + 2
				continue
			}
		}
		if (ua[i]|0x20) == 'v' && len(ua)-i >= 8 && strings.EqualFold(ua[i:i+8], "Version/") {
			j := i + 8
			for j < len(ua) && (ua[j] == '.' || (ua[j] >= '0' && ua[j] <= '9')) {
				j++
			}
			if j > i+8 {
				for j < len(ua) && strings.IndexByte(" \t\n\r\f\v", ua[j]) >= 0 {
					j++
				}
				i = j
				continue
			}
		}
		b.WriteByte(ua[i])
		i++
	}
	return b.String()
}

func isTokenCharUA(s string, i int) bool {
	if i >= len(s) {
		return false
	}
	c := s[i]
	return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-'
}

func isCacheAssetURL(u string) bool {
	if strings.Contains(u, "/assets/") {
		return true
	}
	dot := strings.LastIndexByte(u, '.')
	if dot < 0 {
		return false
	}
	switch asciiLower(u[dot+1:]) {
	case "png", "jpg", "mp3", "ogg", "zip", "pak", "dat", "jpeg", "webp", "wasm", "json":
		return true
	}
	return false
}

func asciiEqualFold(s, t string) bool { return len(s) == len(t) && strings.EqualFold(s, t) }

func parseUpstreamProxy(raw string) *url.URL {
	if raw = strings.TrimSpace(raw); raw == "" {
		return nil
	}
	scheme, rest := "http", raw
	if s, r, ok := strings.Cut(raw, "://"); ok {
		scheme, rest = strings.ToLower(s), r
	}
	if !strings.Contains(rest, "@") {
		if p := strings.Split(rest, ":"); len(p) == 4 {
			return &url.URL{Scheme: scheme, Host: p[0] + ":" + p[1], User: url.UserPassword(p[2], p[3])}
		}
	}
	u, _ := url.Parse(scheme + "://" + rest)
	return u
}

func upstreamReachable(u *url.URL, timeout time.Duration) (bool, error) {
	conn, err := net.DialTimeout("tcp", ensureHostPort(u.Host, "1080"), timeout)
	if err != nil {
		return false, err
	}
	_ = conn.Close()
	return true, nil
}

type Budget struct {
	mu   sync.Mutex
	max  int64
	used int64
}

func NewBudget(max int64) *Budget {
	if max <= 0 {
		max = 200 << 20
	}
	return &Budget{max: max}
}

func (b *Budget) Max() int64 {
	if b == nil {
		return 200 << 20
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.max
}

func (b *Budget) Used() int64 {
	if b == nil {
		return 0
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.used
}

func (b *Budget) Reserve(n int64) int64 {
	if b == nil || n <= 0 {
		return 0
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	left := b.max - b.used
	if left <= 0 {
		return 0
	}
	if n > left {
		n = left
	}
	b.used += n
	return n
}

func (b *Budget) Release(n int64) {
	if b == nil || n <= 0 {
		return
	}
	b.mu.Lock()
	b.used -= n
	if b.used < 0 {
		b.used = 0
	}
	b.mu.Unlock()
}

func (b *Budget) HighWatermark() int64 {
	return int64(float64(b.Max()) * 0.85)
}

func (b *Budget) ShedOrBypass(requested int64) bool {
	if b == nil {
		return false
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	high := int64(float64(b.max) * 0.85)
	return b.used >= high || (requested > 0 && b.used+requested > b.max)
}

func (b *Budget) ReserveWithCleanup(n int64) (int64, func()) {
	granted := b.Reserve(n)
	if granted <= 0 {
		return 0, func() {}
	}
	var once sync.Once
	return granted, func() {
		once.Do(func() {
			b.Release(granted)
		})
	}
}

func (b *Budget) ReserveExact(n int64) (func(), bool) {
	if b == nil || n <= 0 {
		return func() {}, false
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.used+n > b.max {
		return func() {}, false
	}
	b.used += n
	var once sync.Once
	return func() {
		once.Do(func() {
			b.Release(n)
		})
	}, true
}

func (b *Budget) Track(n int64) func() {
	if b == nil {
		return func() {}
	}
	if n <= 0 {
		n = 1 << 20
	}
	b.mu.Lock()
	b.used += n
	b.mu.Unlock()
	var once sync.Once
	return func() {
		once.Do(func() { b.Release(n) })
	}
}

type BufferPool struct {
	pool sync.Pool
	size int
}

func NewBufferPool(size int) *BufferPool {
	if size <= 0 {
		size = 64 << 10
	}
	return &BufferPool{
		size: size,
		pool: sync.Pool{New: func() any { return make([]byte, size) }},
	}
}

func (p *BufferPool) Get() []byte {
	if p == nil {
		return make([]byte, 64<<10)
	}
	b := p.pool.Get().([]byte)
	if cap(b) < p.size {
		return make([]byte, p.size)
	}
	return b[:p.size]
}

func (p *BufferPool) Put(b []byte) {
	if p == nil || b == nil || cap(b) < p.size {
		return
	}
	p.pool.Put(b[:p.size])
}

const UnknownLengthReservation int64 = 1 << 20
const MaxCopyBytes int64 = 1 << 30

func CopyBounded(dst io.Writer, src io.Reader, budget *Budget, pool *BufferPool, max int64) (int64, error) {
	limit := max
	if limit <= 0 || limit > MaxCopyBytes {
		limit = MaxCopyBytes
	}
	tracked := max
	if tracked <= 0 {
		tracked = UnknownLengthReservation
	}
	release := budget.Track(tracked)
	defer release()
	buf := pool.Get()
	defer pool.Put(buf)
	n, err := io.CopyBuffer(dst, io.LimitReader(src, limit), buf)
	if err == nil && limit == MaxCopyBytes && n == limit {
		var probe [1]byte
		if k, _ := src.Read(probe[:]); k > 0 {
			return n, fmt.Errorf("body exceeded %d-byte copy ceiling", MaxCopyBytes)
		}
	}
	return n, err
}

func AtomicReplaceFile(src, dst string) error {
	if err := os.Rename(src, dst); err == nil {
		return nil
	}
	var err error
	for attempt := 0; attempt < 3; attempt++ {
		time.Sleep(20 * time.Millisecond)
		_ = os.Remove(dst)
		if err = os.Rename(src, dst); err == nil {
			return nil
		}
	}
	oldPath := dst + ".old." + fmt.Sprint(time.Now().UnixNano())
	if os.Rename(dst, oldPath) == nil {
		_ = os.Remove(oldPath)
		if os.Rename(src, dst) == nil {
			return nil
		}
	}
	return err
}

func DetectMimeType(path string) string {
	ext := strings.ToLower(filepath.Ext(path))
	if m, ok := extMimeMap[ext]; ok {
		return m
	}
	if mt := mime.TypeByExtension(ext); mt != "" {
		return mt
	}
	return "application/octet-stream"
}

func ReadFileLimited(path string, maxBytes int64) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, maxBytes))
}

func AssetPath(dir, target string) string {
	sum := sha256.Sum256([]byte(target))
	return filepath.Join(dir, hex.EncodeToString(sum[:16]))
}

func MirrorRelPath(target string) string {
	u, err := url.Parse(target)
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Host == "" {
		return ""
	}
	host := strings.ToLower(u.Hostname())
	if host == "" || strings.ContainsAny(host, `<>:"|?*\`) || u.Path == "" || u.Path == "/" ||
		strings.Contains(u.Path, "..") || strings.ContainsAny(u.Path, `<>:"|*\`) {
		return ""
	}
	return host + u.Path
}

func MirrorPathFor(dir, target string) string {
	if dir == "" {
		return ""
	}
	if rel := MirrorRelPath(target); rel != "" {
		return filepath.Join(dir, "files", filepath.FromSlash(rel))
	}
	return ""
}

func isLoopbackHost(h string) bool {
	h = strings.ToLower(strings.TrimSpace(h))
	if h == "localhost" || h == "::1" || h == "0.0.0.0" {
		return true
	}
	addr, err := netip.ParseAddr(h)
	return err == nil && addr.IsLoopback()
}

type hopDiskEntry struct {
	Ok      bool  `json:"ok"`
	Latency int64 `json:"latency_ms"`
	At      int64 `json:"at"`
}

func hopIndexPath(cacheDir string) string {
	if cacheDir == "" {
		return ""
	}
	return filepath.Join(cacheDir, "hop_index.json")
}

func (p *ProxyServer) loadHopIndex() {
	if p.hopIdxPath == "" {
		return
	}
	raw, err := os.ReadFile(p.hopIdxPath)
	if err != nil {
		return
	}
	var stored map[string]hopDiskEntry
	if json.Unmarshal(raw, &stored) != nil {
		return
	}
	p.hopMu.Lock()
	if p.hopIdx == nil {
		p.hopIdx = map[string]hopProbe{}
	}
	for k, v := range stored {
		p.hopIdx[k] = hopProbe{ok: v.Ok, latency: time.Duration(v.Latency) * time.Millisecond, checked: time.Unix(v.At, 0)}
	}
	p.hopMu.Unlock()
	if len(stored) > 0 {
		log.Printf("[UPSTREAM] loaded %d hop measurement(s) from %s", len(stored), p.hopIdxPath)
	}
}

func (p *ProxyServer) saveHopIndex() {
	if p.hopIdxPath == "" {
		return
	}
	p.hopMu.Lock()
	if !p.hopDirty || len(p.hopIdx) == 0 {
		p.hopMu.Unlock()
		return
	}
	out := make(map[string]hopDiskEntry, len(p.hopIdx))
	for k, v := range p.hopIdx {
		out[k] = hopDiskEntry{Ok: v.ok, Latency: v.latency.Milliseconds(), At: v.checked.Unix()}
	}
	p.hopDirty = false
	p.hopMu.Unlock()
	if raw, err := json.Marshal(out); err == nil {
		tmp := p.hopIdxPath + ".tmp"
		if os.WriteFile(tmp, raw, 0o644) == nil {
			if err := os.Rename(tmp, p.hopIdxPath); err != nil {
				log.Printf("[PROXY] rename hop index: %v", err)
			}
		}
	}
}

func (p *ProxyServer) validateExitAtStartup() {
	exit := p.exitURL
	if exit == nil {
		return
	}
	hops := p.hopOrder()
	if len(hops) == 0 {
		log.Printf("[UPSTREAM] fixed exit %s dropped: no hop available to reach it", exit.Redacted())
		p.exitURL = nil
		return
	}
	if isLoopbackHost(exit.Hostname()) && slices.ContainsFunc(hops, func(h *url.URL) bool { return h != nil && !isLoopbackHost(h.Hostname()) }) {
		log.Printf("[UPSTREAM] fixed exit %s is local; a remote hop cannot reach it (it would dial its own localhost). Use it as the plain upstream instead of an exit.", exit.Redacted())
		p.exitURL = nil
		return
	}
	probeDest := net.JoinHostPort(loginHost, "443")
	hops = hops[:min(len(hops), 2)]
	found := make(chan *url.URL, len(hops))
	for _, hop := range hops {
		go func(hop *url.URL) {
			if conn, err := p.openViaHop(hop, exit, probeDest, 3*time.Second); err == nil {
				_ = conn.Close()
				found <- hop
			}
		}(hop)
	}
	select {
	case hop := <-found:
		log.Printf("[UPSTREAM] fixed exit %s carries %s through %s", exit.Redacted(), loginHost, hop.Redacted())
	case <-time.After(3500 * time.Millisecond):
		log.Printf("[UPSTREAM] fixed exit %s dropped: no hop could carry a request through it. Using the plain chain.", exit.Redacted())
		p.exitURL = nil
	}
}

func (p *ProxyServer) recordHop(hop *url.URL, ok bool, took time.Duration) {
	if hop == nil {
		return
	}
	p.hopMu.Lock()
	if p.hopIdx == nil {
		p.hopIdx = map[string]hopProbe{}
	}
	p.hopIdx[hop.String()] = hopProbe{ok: ok, latency: took, checked: time.Now()}
	p.hopDirty = true
	p.hopMu.Unlock()
}

func raceDials(n int, dialFn func(i int) (net.Conn, error)) (net.Conn, int, error) {
	type res struct {
		conn net.Conn
		idx  int
		err  error
	}
	ch := make(chan res, n)
	for i := 0; i < n; i++ {
		go func(i int) {
			c, err := dialFn(i)
			ch <- res{c, i, err}
		}(i)
	}
	var lastErr error
	for i := 0; i < n; i++ {
		r := <-ch
		if r.err == nil {
			go func(rem int) {
				for j := 0; j < rem; j++ {
					if late := <-ch; late.conn != nil {
						_ = late.conn.Close()
					}
				}
			}(n - i - 1)
			return r.conn, r.idx, nil
		}
		lastErr = r.err
	}
	return nil, -1, lastErr
}

func (p *ProxyServer) dialViaExit(ctx context.Context, exit *url.URL, dest string, timeout time.Duration) (net.Conn, *url.URL, error) {
	p.rememberDest(dest)
	hops := p.hopOrder()
	if len(hops) == 0 {
		conn, err := p.dialOne(exit, dest, dest, timeout)
		if err != nil {
			return nil, nil, err
		}
		return conn, exit, nil
	}
	hops = hops[:min(len(hops), 4)]
	conn, _, err := raceDials(len(hops), func(i int) (net.Conn, error) {
		return p.openViaHop(hops[i], exit, dest, timeout)
	})
	if err != nil {
		return nil, nil, cmp.Or(err, errors.New("no hop could reach the exit"))
	}
	p.setPinnedUpstream(exit)
	return conn, exit, nil
}

func (p *ProxyServer) dialUpstreamHttp(u *url.URL, dest string, timeout time.Duration) (net.Conn, error) {
	defPort := "80"
	if strings.EqualFold(u.Scheme, "https") {
		defPort = "443"
	}
	conn, err := net.DialTimeout("tcp", ensureHostPort(u.Host, defPort), timeout)
	if err != nil {
		return nil, err
	}
	if err := httpConnect(conn, dest, userOf(u), p.ua, timeout); err != nil {
		_ = conn.Close()
		return nil, err
	}
	return conn, nil
}

func (p *ProxyServer) dialUpstreamAny(ctx context.Context, dest string, timeout time.Duration) (net.Conn, *url.URL, error) {
	socksTarget := p.resolver.ResolveAddr(ctx, dest, "443")
	p.upstreamMu.Lock()
	preferred := p.lastGood
	p.upstreamMu.Unlock()

	if preferred == nil && isGameDestination(dest) {
		p.pinMu.Lock()
		p.upstreamMu.Lock()
		preferred = p.lastGood
		p.upstreamMu.Unlock()
		if preferred == nil {
			conn, winner, err := p.establishPin(ctx, dest, socksTarget, timeout, nil, false)
			p.pinMu.Unlock()
			return conn, winner, err
		}
		p.pinMu.Unlock()
	}

	if preferred != nil {
		started := time.Now()
		conn, err := p.dialOne(preferred, dest, socksTarget, timeout)
		p.recordHop(preferred, err == nil, time.Since(started))
		if err == nil {
			return conn, preferred, nil
		}
		if isGameDestination(dest) {
			conn, winner, moved, rerr := p.recoverPin(ctx, dest, socksTarget, timeout, preferred)
			if moved {
				if rerr == nil {
					return conn, winner, nil
				}
				return nil, nil, rerr
			}
			live := p.liveGameSessions(gameIdleWindow)
			log.Printf("[UPSTREAM] pinned egress %s failed for %s with %d live game connection(s); refusing to move the exit IP mid-session (%v)",
				preferred.Redacted(), dest, live, err)
			return nil, nil, err
		}
		rest := make([]*url.URL, 0, len(p.upstreams))
		for _, u := range p.upstreams {
			if u != nil && u.String() != preferred.String() {
				rest = append(rest, u)
			}
		}
		if len(rest) == 0 {
			return nil, nil, err
		}
		log.Printf("[UPSTREAM] pinned egress %s failed for background %s; using another hop (the session pin does not move)", preferred.Redacted(), dest)
		return p.raceUpstreams(ctx, rest, dest, socksTarget, timeout)
	}
	return p.raceUpstreams(ctx, p.upstreams, dest, socksTarget, timeout)
}

func (p *ProxyServer) dialOne(u *url.URL, dest, socksTarget string, timeout time.Duration) (net.Conn, error) {
	if u == nil {
		return nil, fmt.Errorf("nil upstream")
	}
	if strings.HasPrefix(strings.ToLower(u.Scheme), "socks5") {
		return dialUpstreamSocks5(u, socksTarget, timeout)
	}
	return p.dialUpstreamHttp(u, dest, timeout)
}

func dialUpstreamSocks5(proxyURL *url.URL, targetHostPort string, timeout time.Duration) (net.Conn, error) {
	base := &net.Dialer{Timeout: timeout, KeepAlive: 30 * time.Second}
	dialer, err := xproxy.SOCKS5("tcp", ensureHostPort(proxyURL.Host, "1080"), socksAuth(proxyURL), base)
	if err != nil {
		return nil, err
	}
	if cd, ok := dialer.(xproxy.ContextDialer); ok {
		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		defer cancel()
		return cd.DialContext(ctx, "tcp", targetHostPort)
	}
	return dialer.Dial("tcp", targetHostPort)
}

func socksAuth(u *url.URL) *xproxy.Auth {
	if u == nil || u.User == nil {
		return nil
	}
	pass, _ := u.User.Password()
	return &xproxy.Auth{User: u.User.Username(), Password: pass}
}

func userOf(u *url.URL) string {
	if u != nil && u.User != nil {
		return u.User.String()
	}
	return ""
}

func httpConnect(conn net.Conn, dest, userinfo, ua string, timeout time.Duration) error {
	if err := conn.SetDeadline(time.Now().Add(timeout)); err != nil {
		return err
	}
	defer func() { _ = conn.SetDeadline(time.Time{}) }()
	auth := ""
	if userinfo != "" {
		auth = "Proxy-Authorization: Basic " + encodeBase64([]byte(userinfo)) + "\r\n"
	}
	req := fmt.Sprintf("CONNECT %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: %s\r\n%s\r\n", dest, dest, ua, auth)
	if _, err := io.WriteString(conn, req); err != nil {
		return err
	}
	return readConnectResponse(conn)
}

func connectThrough(conn net.Conn, scheme, host string, port int, userinfo, ua string) error {
	dest := net.JoinHostPort(host, strconv.Itoa(port))
	if strings.HasPrefix(strings.ToLower(scheme), "socks5") {
		if err := conn.SetDeadline(time.Now().Add(6 * time.Second)); err != nil {
			return err
		}
		defer func() { _ = conn.SetDeadline(time.Time{}) }()
		var auth *xproxy.Auth
		if userinfo != "" {
			user, pass, _ := strings.Cut(userinfo, ":")
			auth = &xproxy.Auth{User: user, Password: pass}
		}
		d, err := xproxy.SOCKS5("tcp", "0.0.0.0:0", auth, ConnDialer{conn})
		if err != nil {
			return err
		}
		_, err = d.Dial("tcp", dest)
		return err
	}
	return httpConnect(conn, dest, userinfo, ua, 6*time.Second)
}

func readConnectResponse(conn net.Conn) error {
	var buf [1]byte
	var cur []byte
	for total := 0; total <= 8192; {
		if _, err := conn.Read(buf[:]); err != nil {
			return err
		}
		total++
		switch buf[0] {
		case '\r':
		case '\n':
			if len(cur) == 0 {
				return nil
			}
			if s := string(cur); strings.HasPrefix(s, "HTTP/") {
				if f := strings.Fields(s); len(f) >= 2 && f[1] != "200" {
					return fmt.Errorf("proxy answered %s", s)
				}
			}
			cur = cur[:0]
		default:
			cur = append(cur, buf[0])
		}
	}
	return errors.New("CONNECT reply too long")
}

func encodeBase64(b []byte) string {
	const enc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
	var sb strings.Builder
	sb.Grow(len(b) * 4 / 3 * 4)
	for i := 0; i < len(b); i += 3 {
		var n uint32
		n |= uint32(b[i]) << 16
		if i+1 < len(b) {
			n |= uint32(b[i+1]) << 8
		}
		if i+2 < len(b) {
			n |= uint32(b[i+2])
		}
		sb.WriteByte(enc[n>>18])
		sb.WriteByte(enc[(n>>12)&0x3F])
		if i+1 < len(b) {
			sb.WriteByte(enc[(n>>6)&0x3F])
		} else {
			sb.WriteByte('=')
		}
		if i+2 < len(b) {
			sb.WriteByte(enc[n&0x3F])
		} else {
			sb.WriteByte('=')
		}
	}
	return sb.String()
}

func (p *ProxyServer) rememberDest(dest string) {
	p.destMu.Lock()
	defer p.destMu.Unlock()
	if slices.Contains(p.dests, dest) {
		return
	}
	if len(p.dests) >= warmMaxDests {
		p.dests = p.dests[1:]
	}
	p.dests = append(p.dests, dest)
}

func (p *ProxyServer) hopOrder() []*url.URL {
	exit := p.exitURL
	p.hopMu.Lock()
	defer p.hopMu.Unlock()
	var good, unknown, bad []*url.URL
	for _, u := range p.upstreams {
		if u == nil || (exit != nil && u.String() == exit.String()) {
			continue
		}
		switch pr, seen := p.hopIdx[u.String()]; {
		case !seen:
			unknown = append(unknown, u)
		case pr.ok:
			good = append(good, u)
		default:
			bad = append(bad, u)
		}
	}
	slices.SortStableFunc(good, func(a, b *url.URL) int {
		return cmp.Compare(p.hopIdx[a.String()].latency, p.hopIdx[b.String()].latency)
	})
	return slices.Concat(good, unknown, bad)
}

func (p *ProxyServer) openViaHop(hop, exit *url.URL, dest string, timeout time.Duration) (net.Conn, error) {
	exitPort := 1080
	if n, err := strconv.Atoi(exit.Port()); err == nil && n > 0 {
		exitPort = n
	}
	targetHost, targetPortStr, err := net.SplitHostPort(dest)
	if err != nil {
		targetHost, targetPortStr = dest, "443"
	}
	targetPort := 443
	if n, err := strconv.Atoi(targetPortStr); err == nil && n > 0 && n <= 65535 {
		targetPort = n
	}
	exitAddr := net.JoinHostPort(exit.Hostname(), strconv.Itoa(exitPort))
	started := time.Now()
	conn, err := p.dialOne(hop, exitAddr, exitAddr, timeout)
	if err != nil {
		p.recordHop(hop, false, time.Since(started))
		return nil, err
	}
	if err = connectThrough(conn, exit.Scheme, targetHost, targetPort, userOf(exit), p.ua); err != nil {
		_ = conn.Close()
		p.recordHop(hop, false, time.Since(started))
		return nil, err
	}
	p.recordHop(hop, true, time.Since(started))
	return conn, nil
}

func (p *ProxyServer) establishPin(ctx context.Context, dest, socksTarget string, timeout time.Duration, skip *url.URL, resume bool) (net.Conn, *url.URL, error) {
	order, why := p.pinCandidates(skip)
	if len(order) == 0 {
		return nil, nil, fmt.Errorf("no upstream configured")
	}
	first := order[0]
	started := time.Now()
	conn, err := p.dialOne(first, dest, socksTarget, timeout)
	p.recordHop(first, err == nil, time.Since(started))
	if err == nil {
		p.setPinnedUpstream(first)
		p.logPin(first, resume, why)
		return conn, first, nil
	}
	p.markPinDead(first)
	if len(order) == 1 {
		return nil, nil, err
	}
	log.Printf("[UPSTREAM] %s %s did not carry the first dial (%v); choosing another", why, first.Redacted(), err)
	conn, winner, rerr := p.raceUpstreams(ctx, order[1:], dest, socksTarget, timeout)
	if rerr != nil {
		return nil, nil, rerr
	}
	p.setPinnedUpstream(winner)
	p.logPin(winner, resume, "the first choice was unreachable")
	return conn, winner, nil
}

func (p *ProxyServer) pinCandidates(skip *url.URL) ([]*url.URL, string) {
	order := make([]*url.URL, 0, len(p.upstreams))
	for _, u := range p.upstreams {
		if u == nil || (skip != nil && u.String() == skip.String()) || p.pinRecentlyDead(u) {
			continue
		}
		order = append(order, u)
	}
	if len(order) > 0 {
		why := "the supervisor's pick"
		if skip != nil {
			why = "the dead address was skipped"
		}
		return order, why
	}
	for _, u := range p.upstreams {
		if u != nil {
			order = append(order, u)
		}
	}
	if len(order) > 0 {
		return order, "every hop was cooling down; retrying the chain"
	}
	return nil, "no upstream configured"
}

func (p *ProxyServer) logPin(winner *url.URL, resume bool, why string) {
	if resume {
		log.Printf("[UPSTREAM] session egress re-pinned to %s (%s; the previous address is dead and no game traffic is live — this is a new session)", winner.Redacted(), why)
		return
	}
	log.Printf("[UPSTREAM] session egress pinned to %s (%s; one address for this session)", winner.Redacted(), why)
}

func (p *ProxyServer) markPinDead(u *url.URL) {
	if u == nil {
		return
	}
	key := u.String()
	p.pinDeadMu.Lock()
	if p.pinDead == nil {
		p.pinDead = make(map[string]time.Time)
	}
	p.pinDead[key] = time.Now().Add(pinDeadCooldown)
	p.pinDeadMu.Unlock()
}

func (p *ProxyServer) pinRecentlyDead(u *url.URL) bool {
	if u == nil {
		return false
	}
	key := u.String()
	now := time.Now()
	p.pinDeadMu.Lock()
	until, ok := p.pinDead[key]
	if ok && !now.Before(until) {
		delete(p.pinDead, key)
		ok = false
	}
	p.pinDeadMu.Unlock()
	return ok
}

func (p *ProxyServer) recoverPin(ctx context.Context, dest, socksTarget string, timeout time.Duration, dead *url.URL) (net.Conn, *url.URL, bool, error) {
	p.pinMu.Lock()
	defer p.pinMu.Unlock()

	if p.liveGameSessions(gameIdleWindow) > 0 {
		return nil, nil, false, nil
	}

	p.markPinDead(dead)

	p.upstreamMu.Lock()
	current := p.lastGood
	p.upstreamMu.Unlock()

	if current == nil {
		conn, winner, err := p.establishPin(ctx, dest, socksTarget, timeout, dead, true)
		return conn, winner, true, err
	}
	if dead != nil && current.String() != dead.String() {
		started := time.Now()
		conn, err := p.dialOne(current, dest, socksTarget, timeout)
		p.recordHop(current, err == nil, time.Since(started))
		if err != nil {
			p.markPinDead(current)
		}
		return conn, current, true, err
	}

	log.Printf("[UPSTREAM] pinned egress %s is dead and no game traffic is live; the session it protected is gone, so a new one may use another address", current.Redacted())
	p.upstreamMu.Lock()
	p.lastGood = nil
	p.upstreamMu.Unlock()
	conn, winner, err := p.establishPin(ctx, dest, socksTarget, timeout, current, true)
	return conn, winner, true, err
}

func (p *ProxyServer) setPinnedUpstream(u *url.URL) {
	if u == nil {
		return
	}
	p.upstreamMu.Lock()
	if p.lastGood == nil {
		p.lastGood = u
	}
	p.upstreamMu.Unlock()
}

func (p *ProxyServer) registerGameTunnelFor(dest string) (*GameTunnel, func()) {
	if !gameSessionDestination(dest) {
		return nil, func() {}
	}
	return p.registerGameTunnel()
}

func (p *ProxyServer) registerGameTunnel() (*GameTunnel, func()) {
	t := &GameTunnel{}
	p.gameMu.Lock()
	if p.gameConns == nil {
		p.gameConns = make(map[*GameTunnel]struct{})
	}
	p.gameConns[t] = struct{}{}
	p.gameMu.Unlock()
	return t, func() {
		p.gameMu.Lock()
		delete(p.gameConns, t)
		p.gameMu.Unlock()
	}
}

func (p *ProxyServer) liveGameSessions(window time.Duration) int {
	cutoff := time.Now().Add(-window).UnixNano()
	p.gameMu.Lock()
	defer p.gameMu.Unlock()
	live := 0
	for t := range p.gameConns {
		if t.ReceivedSince(cutoff) {
			live++
		}
	}
	return live
}

func isGameDestination(dest string) bool {
	host := destinationHost(dest)
	if host == "dofus.local" || host == "dofus.localhost" {
		return true
	}
	for _, suffix := range []string{".ankama.com", ".ankama-games.com", ".dofus-touch.com"} {
		if strings.HasSuffix(host, suffix) {
			return true
		}
	}
	return false
}

func destinationHost(dest string) string {
	host := dest
	if h, _, err := net.SplitHostPort(dest); err == nil {
		host = h
	}
	return strings.ToLower(strings.TrimSuffix(host, "."))
}

func gameSessionDestination(dest string) bool {
	host := destinationHost(dest)
	return host == "dofus.local" || host == "dofus.localhost"
}

func (p *ProxyServer) raceUpstreams(ctx context.Context, order []*url.URL, dest, socksTarget string, timeout time.Duration) (net.Conn, *url.URL, error) {
	if len(order) == 0 {
		return nil, nil, fmt.Errorf("no upstream configured")
	}
	conn, idx, err := raceDials(len(order), func(i int) (net.Conn, error) {
		u := order[i]
		started := time.Now()
		c, err := p.dialOne(u, dest, socksTarget, timeout)
		p.recordHop(u, err == nil, time.Since(started))
		return c, err
	})
	if err != nil {
		return nil, nil, cmp.Or(err, fmt.Errorf("no upstream configured"))
	}
	return conn, order[idx], nil
}

func (p *ProxyServer) dialUpstreamOrDirect(ctx context.Context, dest string) (net.Conn, error) {
	start := time.Now()
	conn, err := p.doDial(ctx, dest)
	p.telemetry.recordDial(float64(time.Since(start).Microseconds())/1000.0, err)
	return conn, err
}

func (p *ProxyServer) dialDirect(ctx context.Context, dest string) (net.Conn, error) {
	target := p.resolver.ResolveAddr(ctx, dest, "443")
	return (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 30 * time.Second}).DialContext(ctx, "tcp", target)
}

func (p *ProxyServer) doDial(ctx context.Context, dest string) (net.Conn, error) {
	if host, port, err := net.SplitHostPort(dest); err == nil {
		if h := strings.ToLower(host); h == "dofus.local" || h == "dofus.localhost" {
			mapped := net.JoinHostPort(loginHost, port)
			virtualHostRewriteOnce.Do(func() {
				log.Printf("[ROUTE] %s -> %s (the client resolved its socket against the page origin)", dest, mapped)
			})
			dest = mapped
		}
	}
	if p.exitURL != nil {
		p.exitMu.Lock()
		blocked := time.Now().Before(p.exitBlockedUntil)
		p.exitMu.Unlock()
		if !blocked {
			if conn, _, err := p.dialViaExit(ctx, p.exitURL, dest, 6*time.Second); err == nil {
				return conn, nil
			} else {
				p.exitMu.Lock()
				p.exitBlockedUntil = time.Now().Add(exitCooldown)
				p.exitMu.Unlock()
				if isGameDestination(dest) {
					log.Printf("[UPSTREAM] fixed exit %s unreachable (%v); refusing to dial %s over a different address", p.exitURL.Redacted(), err, dest)
					return nil, fmt.Errorf("fixed exit %s unavailable; refusing to change the session's exit IP: %w", p.exitURL.Redacted(), err)
				}
				log.Printf("[UPSTREAM] fixed exit %s unreachable through any hop (%v); background traffic uses the plain chain for the next %s",
					p.exitURL.Redacted(), err, exitCooldown)
			}
		} else if isGameDestination(dest) {
			return nil, fmt.Errorf("fixed exit %s is cooling down after a failure; refusing to dial %s over a different address", p.exitURL.Redacted(), dest)
		}
	}
	if p.upstreamURL != nil {
		if len(p.upstreams) > 0 {
			var err error
			for attempt := 0; attempt < 3; attempt++ {
				if attempt > 0 {
					time.Sleep(time.Duration(attempt) * 1500 * time.Millisecond)
				}
				if conn, _, dialErr := p.dialUpstreamAny(ctx, dest, 6*time.Second); dialErr == nil {
					return conn, nil
				} else {
					err = dialErr
				}
			}
			if p.allowDirect {
				upstreamFallbackOnce.Do(func() {
					log.Printf("[UPSTREAM] dial to %s via %s failed (%v); -allow-direct is set, so falling back to a DIRECT connection. Ankama will see this machine's real IP.",
						dest, p.upstreamURL.Redacted(), err)
				})
				return p.dialDirect(ctx, dest)
			}
			upstreamFallbackOnce.Do(func() {
				log.Printf("[UPSTREAM] dial to %s via %s failed (%v); refusing to fall back to a direct connection because that would expose the real IP.",
					dest, p.upstreamURL.Redacted(), err)
			})
			return nil, fmt.Errorf("upstream %s unavailable and direct dial disabled: %w", p.upstreamURL.Redacted(), err)
		}
		return p.dialUpstreamHttp(p.upstreamURL, dest, 5*time.Second)
	}
	return p.dialDirect(ctx, dest)
}

func (p *ProxyServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if isLocalRequestHost(r.Host) {
		switch {
		case strings.HasPrefix(r.URL.Path, "/__cdn/"):
			if !isLoopbackRequestHost(r.Host, p.port) || !isAllowedOrigin(r.Header.Get("Origin")) {
				http.Error(w, "Forbidden", http.StatusForbidden)
				return
			}
			p.handleCDNRelay(w, r)
			return
		case r.URL.Path == "/__files" || r.URL.Path == "/__warm" || r.URL.Path == "/__delete":
			if !p.adminAuthorized(r) {
				http.Error(w, "Proxy Authentication Required", http.StatusProxyAuthRequired)
				return
			}
			p.handleAssetStore(w, r)
			return
		case strings.HasPrefix(r.URL.Path, "/debug/pprof"):
			if !p.adminAuthorized(r) {
				http.Error(w, "Proxy Authentication Required", http.StatusProxyAuthRequired)
				return
			}
			http.DefaultServeMux.ServeHTTP(w, r)
			return
		}
	}
	isLocal := isLoopbackRequestHost(r.Host, p.port)
	if r.Method == http.MethodGet && isLocal {
		switch r.URL.Path {
		case "/__health", "/__telemetry", "/__audit", "/__profiler":
			if !p.adminAuthorized(r) {
				http.Error(w, "Proxy Authentication Required", http.StatusProxyAuthRequired)
				return
			}
			if r.URL.Path == "/__profiler" {
				var m runtime.MemStats
				runtime.ReadMemStats(&m)
				w.Header().Set("Content-Type", "application/json")
				payload := map[string]any{
					"heap_inuse_bytes": m.HeapInuse,
					"heap_alloc_bytes": m.HeapAlloc,
					"heap_sys_bytes":   m.HeapSys,
					"num_goroutine":    runtime.NumGoroutine(),
					"conns_active":     p.telemetry.snapshot().connsActive,
					"gc_cycles":        m.NumGC,
					"total_alloc":      m.TotalAlloc,
				}
				if err := json.NewEncoder(w).Encode(payload); err != nil {
					log.Printf("[PROXY] encode telemetry: %v", err)
				}
				return
			}
			if r.URL.Path == "/__audit" {
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write(p.auditOutboundIP())
				return
			}
			w.Header().Set("Content-Type", "application/json")
			s := p.telemetry.snapshot()
			document := map[string]any{
				"status":      "ok",
				"port":        int64(p.port),
				"model":       p.model,
				"rtt_ms":      s.lastRTTMs,
				"rtt_avg_ms":  s.avgRTTMs,
				"sent_bytes":  int64(s.bytesSent),
				"recv_bytes":  int64(s.bytesRecv),
				"conns_total": int64(s.connsTotal),
				"conns_failed": int64(s.connsFailed),
				"conns_active": s.connsActive,
				"timestamp":   time.Now().Unix(),
			}
			encoded, err := json.Marshal(document)
			if err != nil {
				http.Error(w, "telemetry encode failed", http.StatusInternalServerError)
				return
			}
			_, _ = w.Write(encoded)
			return
		}
	}
	if r.Method == http.MethodGet && (r.URL.Path == "/authorized" || r.URL.Path == "/login-authorized" || strings.HasPrefix(r.URL.Path, "/oauth/callback")) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		qs := ""
		if r.URL.RawQuery != "" {
			qs = "?" + r.URL.RawQuery
		}
		_, _ = fmt.Fprintf(w, `<!DOCTYPE html><html><head><title>Authorization Success</title></head><body><script>if(window.opener&&window.opener.__onDeepLinkCallback){window.opener.__onDeepLinkCallback(window.location.href);}window.location.href="dofustouch://authorized%s";</script><h2>Authorization Successful</h2><p>Redirecting back to Dofus Touch...</p></body></html>`, qs)
		return
	}
	switch {
	case r.Method == http.MethodConnect:
		if !isAllowedDestination(r.Host) {
			http.Error(w, "Destination not allowed", http.StatusForbidden)
			return
		}
		p.handleConnect(w, r)
	case strings.EqualFold(r.Header.Get("Upgrade"), "websocket"):
		if !isAllowedDestination(r.Host) {
			http.Error(w, "Destination not allowed", http.StatusForbidden)
			return
		}
		p.handleWebSocket(w, r)
	default:
		p.handleHTTP(w, r)
	}
}

func (p *ProxyServer) auditOutboundIP() []byte {
	errResp := func(msg, verdict string) []byte {
		res, _ := json.Marshal(map[string]any{
			"status":  "error", "port": p.port, "model": p.model,
			"message": msg, "verdict": verdict, "risk_score": 50,
		})
		return res
	}
	client := &http.Client{
		Transport: &http.Transport{
			DialContext:           func(ctx context.Context, _, addr string) (net.Conn, error) { return p.dialUpstreamOrDirect(ctx, addr) },
			ResponseHeaderTimeout: 5 * time.Second,
		},
		Timeout: 6 * time.Second,
	}
	resp, err := client.Get(ipLookupURL)
	if err != nil {
		return errResp(err.Error(), "LOOKUP_OFFLINE")
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	if err != nil {
		return errResp(err.Error(), "LOOKUP_READ_ERROR")
	}
	var info struct {
		Status, Query, ISP, Org, AS, Country, City, Message string
		Mobile, Proxy, Hosting                              bool
	}
	if json.Unmarshal(body, &info) != nil || info.Status != "success" {
		return errResp("upstream_ip_api_error", "UNKNOWN")
	}
	riskScore, verdict := 0, "SAFE_RESIDENTIAL"
	switch {
	case info.Hosting:
		riskScore, verdict = 85, "DANGEROUS_DATACENTER"
	case info.Mobile:
		riskScore, verdict = 0, "PRISTINE_CELLULAR_4G"
	case info.Proxy:
		riskScore, verdict = 45, "SUSPICIOUS_PUBLIC_PROXY"
	}
	res, _ := json.Marshal(map[string]any{
		"status":    "ok", "port": p.port, "model": p.model, "outbound_ip": info.Query,
		"isp": info.ISP, "org": info.Org, "asn": info.AS, "country": info.Country, "city": info.City,
		"is_cellular": info.Mobile, "is_hosting": info.Hosting, "is_proxy": info.Proxy,
		"risk_score": riskScore, "verdict": verdict,
	})
	return res
}

func tuneTCPConn(c net.Conn) {
	_ = c.SetDeadline(time.Time{})
	if tc, ok := c.(*net.TCPConn); ok {
		_ = tc.SetKeepAlive(true)
		_ = tc.SetKeepAlivePeriod(30 * time.Second)
		_ = tc.SetNoDelay(true)
	}
}

func halfCloseOrClose(c net.Conn) {
	if cw, ok := c.(closeWriter); ok {
		_ = cw.CloseWrite()
	} else {
		_ = c.Close()
	}
}

func (p *ProxyServer) pipeTunnel(clientConn net.Conn, clientBuf *bufio.ReadWriter, destConn net.Conn, tunnel *GameTunnel, pre *Prelude) {
	tuneTCPConn(clientConn)
	tuneTCPConn(destConn)
	var sentBytes, recvBytes int64
	done := make(chan struct{}, 2)
	copyDir := func(dst, src net.Conn, counter *int64, lead []byte, buffered *bufio.ReadWriter, touch func()) {
		out := io.Writer(dst)
		if tunnel != nil && touch != nil {
			out = ActivityWriter{W: dst, Touch: touch}
		}
		if len(lead) > 0 {
			n, _ := out.Write(lead)
			atomic.AddInt64(counter, int64(n))
		}
		if buffered != nil && buffered.Reader.Buffered() > 0 {
			n, _ := io.CopyN(out, buffered, int64(buffered.Reader.Buffered()))
			atomic.AddInt64(counter, n)
		}
		buf := bufPool.Get().([]byte)
		n, _ := io.CopyBuffer(out, src, buf)
		atomic.AddInt64(counter, n)
		bufPool.Put(buf)
		halfCloseOrClose(dst)
		done <- struct{}{}
	}
	var leadServer, leadClient []byte
	if pre != nil {
		leadServer, leadClient = pre.ToServer, pre.ToClient
	}
	go copyDir(destConn, clientConn, &sentBytes, leadServer, clientBuf, tunnel.Touch)
	go copyDir(clientConn, destConn, &recvBytes, leadClient, nil, tunnel.TouchReceived)
	<-done
	drainTimer := time.NewTimer(4 * time.Second)
	select {
	case <-done:
		drainTimer.Stop()
	case <-drainTimer.C:
	}
	_ = destConn.Close()
	_ = clientConn.Close()
	p.telemetry.recordClose(atomic.LoadInt64(&sentBytes), atomic.LoadInt64(&recvBytes))
}

func readClientPrelude(c net.Conn, clientBuf *bufio.ReadWriter) []byte {
	return readClientPreludeRaw(c, clientBuf, firstClientPayloadWait)
}

func readClientPreludeRaw(c net.Conn, clientBuf *bufio.ReadWriter, firstWait time.Duration) []byte {
	var out []byte
	if clientBuf != nil && clientBuf.Reader.Buffered() > 0 {
		n := clientBuf.Reader.Buffered()
		b := make([]byte, n)
		if _, err := io.ReadFull(clientBuf, b); err == nil {
			out = b
		}
	}
	if len(out) == 0 {
		_ = c.SetReadDeadline(time.Now().Add(firstWait))
		b := make([]byte, 8192)
		n, _ := c.Read(b)
		_ = c.SetReadDeadline(time.Time{})
		if n > 0 {
			out = b[:n]
		}
	}
	if len(out) >= 5 && out[0] == 0x16 {
		if need := 5 + int(binary.BigEndian.Uint16(out[3:5])); need > len(out) && need <= 5+18432 {
			rest := make([]byte, need-len(out))
			_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
			n, _ := io.ReadFull(c, rest)
			_ = c.SetReadDeadline(time.Time{})
			if n > 0 {
				out = append(out, rest[:n]...)
			}
		}
	}
	return out
}

func proveRoute(destConn net.Conn, payload []byte) ([]byte, bool) {
	_ = destConn.SetWriteDeadline(time.Now().Add(3 * time.Second))
	if _, err := destConn.Write(payload); err != nil {
		return nil, false
	}
	_ = destConn.SetDeadline(time.Now().Add(firstByteProveTimeout))
	buf := make([]byte, 8192)
	n, _ := destConn.Read(buf)
	_ = destConn.SetDeadline(time.Time{})
	if n > 0 {
		return buf[:n], true
	}
	return nil, false
}

func (p *ProxyServer) proveGameUpstream(clientConn net.Conn, clientBuf *bufio.ReadWriter, destConn net.Conn, routed *url.URL, dest string) (net.Conn, *url.URL, *Prelude) {
	first := readClientPrelude(clientConn, clientBuf)
	pre := &Prelude{ToServer: first}
	if len(first) == 0 {
		return destConn, routed, nil
	}
	if answer, ok := proveRoute(destConn, first); ok {
		pre.ToClient = answer
		return destConn, routed, pre
	}
	for attempt := 0; attempt < 2; attempt++ {
		ctx, cancel := context.WithTimeout(context.Background(), 9*time.Second)
		socksTarget := p.resolver.ResolveAddr(ctx, dest, "443")
		next, winner, moved, err := p.recoverPin(ctx, dest, socksTarget, 6*time.Second, routed)
		cancel()
		if !moved {
			log.Printf("[UPSTREAM] %s has not answered the game handshake yet, but another game tunnel is live; keeping the pin", routed.Redacted())
			return destConn, routed, pre
		}
		if err != nil {
			log.Printf("[UPSTREAM] %s swallowed the game handshake and no other hop could be dialled (%v); leaving the tunnel on the current hop", routed.Redacted(), err)
			return destConn, routed, pre
		}
		_ = destConn.Close()
		log.Printf("[UPSTREAM] %s swallowed the game handshake for %s; moving to %s before any byte was delivered", routed.Redacted(), dest, winner.Redacted())
		destConn, routed = next, winner
		if answer, ok := proveRoute(destConn, first); ok {
			pre.ToClient = answer
			return destConn, routed, pre
		}
		p.markPinDead(routed)
	}
	log.Printf("[UPSTREAM] no egress carried a first byte for %s; the tunnel stays on %s and the request may fail", dest, routed.Redacted())
	return destConn, routed, pre
}

func (p *ProxyServer) dialTunnel(host, defPort string) (net.Conn, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 7*time.Second)
	defer cancel()
	return p.dialUpstreamOrDirect(ctx, ensureHostPort(host, defPort))
}

func (p *ProxyServer) handleConnect(w http.ResponseWriter, r *http.Request) {
	if !isAllowedDestination(r.Host) {
		http.Error(w, "Destination not allowed", http.StatusForbidden)
		return
	}
	dest := ensureHostPort(r.Host, "443")
	destConn, err := p.dialTunnel(r.Host, "443")
	if err != nil {
		http.Error(w, "Connection Failed: "+err.Error(), http.StatusBadGateway)
		return
	}
	hijacker, ok := w.(http.Hijacker)
	if !ok {
		_ = destConn.Close()
		http.Error(w, "Hijacking not supported", http.StatusInternalServerError)
		return
	}
	clientConn, clientBuf, err := hijacker.Hijack()
	if err != nil {
		_ = destConn.Close()
		http.Error(w, "Hijack failed: "+err.Error(), http.StatusServiceUnavailable)
		return
	}
	if _, err = clientConn.Write(tunnelEstablished); err != nil {
		_ = destConn.Close()
		_ = clientConn.Close()
		return
	}
	if !p.quiet && strings.Contains(dest, "ankama") {
		log.Printf("[TUNNEL] CONNECT -> %s (%s)", dest, p.model)
	}
	var tunnel *GameTunnel
	if isGameDestination(dest) {
		var release func()
		tunnel, release = p.registerGameTunnelFor(dest)
		defer release()
	}
	p.pipeTunnel(clientConn, clientBuf, destConn, tunnel, nil)
}

func (p *ProxyServer) handleWebSocket(w http.ResponseWriter, r *http.Request) {
	hj, ok := w.(http.Hijacker)
	if !ok {
		http.Error(w, "Webserver does not support hijacking", http.StatusInternalServerError)
		return
	}
	clientConn, clientBuf, err := hj.Hijack()
	if err != nil {
		http.Error(w, err.Error(), http.StatusServiceUnavailable)
		return
	}
	destConn, err := p.dialTunnel(r.Host, "80")
	if err != nil {
		_ = clientConn.Close()
		return
	}
	p.sanitizeRequestHeaders(r.Header)
	r.RequestURI = ""
	if r.URL != nil {
		r.URL.Scheme, r.URL.Host = "", ""
	}
	if err := r.Write(destConn); err != nil {
		_ = destConn.Close()
		_ = clientConn.Close()
		return
	}
	var tunnel *GameTunnel
	if isGameDestination(r.Host) {
		var release func()
		tunnel, release = p.registerGameTunnelFor(r.Host)
		defer release()
	}
	p.pipeTunnel(clientConn, clientBuf, destConn, tunnel, nil)
}

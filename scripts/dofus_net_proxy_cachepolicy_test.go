package main

// Cache-policy regression tests for the 2026-11-21 empty-map-body incident.
//
// The relay answered a map JSON request with HTTP 200 and a zero-byte body and
// marked it `immutable` for a week. Chromium pinned that response, so every
// later attempt was answered from cache without the request ever reaching the
// relay, and the client reported ASSET_MISSING with a pink placeholder map.
//
// Two invariants keep that from coming back:
//   - JSON (and anything empty) is never marked immutable;
//   - the `bv` generation tag the client appends is stripped before the relay
//     builds its upstream URL and disk-cache key.

import (
	"bytes"
	"io"
	"net/http"
	"testing"
)

func TestStripCacheGeneration(t *testing.T) {
	cases := []struct{ in, want string }{
		{"", ""},
		{"bv=8cc6e7305a", ""},
		{"bv", ""},
		{"foo=1&bv=8cc6e7305a", "foo=1"},
		{"bv=8cc6e7305a&foo=1", "foo=1"},
		{"a=1&bv=8cc6e7305a&b=2", "a=1&b=2"},
		{"a=1&b=2", "a=1&b=2"},
		{"bval=1", "bval=1"},
		{"a=1&bval=1", "a=1&bval=1"},
		{"bv=8cc6e7305a&", ""},
	}
	for _, c := range cases {
		if got := stripCacheGeneration(c.in); got != c.want {
			t.Errorf("stripCacheGeneration(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}

func TestBestEffortTeeClientBodySurvivesCacheFailure(t *testing.T) {
	var client bytes.Buffer
	tee := &bestEffortTee{client: &client, cache: failingWriter{}}
	n, err := tee.Write([]byte("map-body"))
	if err != nil {
		t.Fatalf("client write must not fail because the cache did: %v", err)
	}
	if n != len("map-body") || client.String() != "map-body" {
		t.Fatalf("client got %d bytes %q", n, client.String())
	}
	if tee.caught == nil {
		t.Fatalf("cache failure was not recorded")
	}
}

type failingWriter struct{}

func (failingWriter) Write(p []byte) (int, error) { return 0, io.ErrClosedPipe }

func TestAssetCacheHeadersNeverPinJSON(t *testing.T) {
	jsonURLs := []string{
		"https://dofustouch.cdn.ankama.com/assets/3.3.11_1h-/maps/147062786.json",
		"https://dofustouch.cdn.ankama.com/assets/3.3.11_1h-/maps/147062786.json?bv=8cc6e7305a",
		"https://static.ankama.com/dofus-touch/config.json",
		"https://example.invalid/data.JSON",
	}
	for _, u := range jsonURLs {
		h := http.Header{}
		setAssetCacheHeaders(h, u, 9344)
		if got := h.Get("Cache-Control"); got != "no-store" {
			t.Errorf("setAssetCacheHeaders(%q, 9344) = %q, want no-store", u, got)
		}
	}

	// An empty body is never pinnable, whatever the extension.
	h := http.Header{}
	setAssetCacheHeaders(h, "https://dofustouch.cdn.ankama.com/assets/x/tile.png", 0)
	if got := h.Get("Cache-Control"); got != "no-store" {
		t.Errorf("empty body got Cache-Control %q, want no-store", got)
	}

	// A versioned binary asset keeps the long immutable policy.
	h = http.Header{}
	setAssetCacheHeaders(h, "https://dofustouch.cdn.ankama.com/assets/3.3.11_1h-/gfx/tile.png", 4096)
	if got := h.Get("Cache-Control"); got != "public, max-age=604800, immutable" {
		t.Errorf("binary asset got Cache-Control %q", got)
	}
}

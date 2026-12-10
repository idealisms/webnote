package main

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"
)

func TestStoredText(t *testing.T) {
	data, err := os.ReadFile("testdata/convert.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct{ Name, Text, Stored string }
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for _, c := range cases {
		got := storedText(jsEscape(c.Text))
		if text := jsUnescape(got); text != c.Stored {
			t.Errorf("%s: storedText(%q) = %q, want %q", c.Name, c.Text, text, c.Stored)
		}
		if again := storedText(got); again != got {
			t.Errorf("%s: saved again, it's %q, want %q", c.Name, jsUnescape(again), c.Stored)
		}
	}
}

// Text without HTML is stored exactly as it was sent, whatever its escaping.
func TestStoredTextUnchanged(t *testing.T) {
	for _, s := range []string{"", "plain", "%u5D9 %zz 100%", "%uD800", "caf%E9 &amp; a > b", "é%26lt%3Bb"} {
		if got := storedText(s); got != s {
			t.Errorf("storedText(%q) = %q", s, got)
		}
	}
}

func TestJSEscape(t *testing.T) {
	const text = "aZ09@*_+-./ ~!%é\n☃😀"
	const want = "aZ09@*_+-./%20%7E%21%25%E9%0A%u2603%uD83D%uDE00"
	if got := jsEscape(text); got != want {
		t.Errorf("jsEscape = %q, want %q", got, want)
	}
	if got := jsUnescape(want); got != text {
		t.Errorf("jsUnescape = %q, want %q", got, text)
	}
	if got := jsUnescape("%u5D9 %zz 100% %3"); got != "%u5D9 %zz 100% %3" {
		t.Errorf("jsUnescape of invalid escapes = %q", got)
	}
}

func TestStoredTextStaysFast(t *testing.T) {
	for _, s := range []string{"<", "<b>", "<!--", "<a ", `<a "`, `<a b="`, "<b><i>", "<a href=http://e.com>",
		"<a href=http://e.com>x</a>", "<u>a</u>", "<a x=' ", "[<b>]</b>"} {
		text := jsEscape(strings.Repeat(s, 1_000_000/len(s)))
		start := time.Now()
		got := storedText(text)
		if d := time.Since(start); d > 10*time.Second {
			t.Errorf("%q repeated took %v", s, d)
		}
		if strings.Contains(got, "%3C") {
			t.Errorf("%q repeated: a < is left", s)
		}
	}
}

// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// Seen live: Django ran, its database and its worker did, and the page came without its styles because nobody served them.
func TestAPageIsLookedAtTheWayAVisitorSeesIt(t *testing.T) {
	page := func(head string) string {
		return "<!doctype html><html><head>" + head + "</head><body>Hello</body></html>"
	}
	for name, one := range map[string]struct{ body, says string }{
		"no styles come":         {page(`<link rel="stylesheet" href="/static/gone.css">`), "none of its styles do: /static/gone.css answers with 404"},
		"nor two of them":        {page(`<link href='gone.css' rel='preload stylesheet'><link rel=stylesheet href=/also-gone.css>`), "none of its styles"},
		"no scripts come":        {page(`<link rel="stylesheet" href="/here.css"><script type="module" src="/assets/gone.js?v=1&amp;x=2"></script>`), "none of its scripts do: /assets/gone.js"},
		"everything comes":       {page(`<link rel="stylesheet" href="here.css"><script src="/here.js"></script>`), ""},
		"one of two comes":       {page(`<link rel="stylesheet" href="/gone.css"><link rel="stylesheet" href="/here.css">`), ""},
		"they are elsewhere":     {page(`<link rel="stylesheet" href="https://fonts.invalid/x.css"><script>inline()</script>`), ""},
		"an icon is no style":    {page(`<link rel="icon" href="/gone.ico">`), ""},
		"there is nothing to it": {page(""), ""},
		"nginx greets":           {"<!DOCTYPE html><html><head><title>Welcome to nginx!</title></head><body><h1>Welcome to nginx!</h1></body></html>", "the welcome page of nginx itself"},
		"so does Apache":         {"<html><body><h1>It works!</h1></body></html>", "the welcome page of Apache itself"},
		"a project says so too":  {page("<title>Our shop works!</title>"), ""},
		"it is no page":          {`{"html": "<link rel=\"stylesheet\" href=\"/gone.css\">"}`, ""},
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch {
				case r.URL.Path == "/":
					http.Redirect(w, r, "/shop/", http.StatusFound)
				case r.URL.Path == "/shop/":
					_, _ = io.WriteString(w, one.body)
				case !strings.Contains(r.URL.Path, "here"):
					w.WriteHeader(http.StatusNotFound)
				}
			}))
			defer server.Close()
			said := MissingFromPage(context.Background(), server.URL)
			if (one.says == "") != (said == "") || !strings.Contains(said, one.says) {
				t.Errorf("said %q", said)
			}
		})
	}
	if said := MissingFromPage(context.Background(), "http://127.0.0.1:1"); said != "" {
		t.Errorf("what does not answer is found by others: %q", said)
	}
}


// Seen live: a React page was built and nobody served it. Its address said "Cannot GET /", and an answer is an answer.
func TestAVisitorGetsAPageOrSomethingElse(t *testing.T) {
	answer, status := "", http.StatusOK
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = io.WriteString(w, answer)
	}))
	defer server.Close()
	for _, one := range []struct {
		answer string
		status int
		shows  bool
		says   string
	}{
		{"<!DOCTYPE html><title>Board</title>", 200, true, ""},
		{"<html><body>Cannot GET /</body></html>", 404, false, "HTTP 404"},
		{`{"message": "API"}`, 200, false, "no page"},
	} {
		answer, status = one.answer, one.status
		if shows, says := ShowsPage(context.Background(), server.URL); shows != one.shows || !strings.Contains(says, one.says) {
			t.Errorf("%q: %v %q", one.answer, shows, says)
		}
	}
	if shows, says := ShowsPage(context.Background(), "http://127.0.0.1:1"); shows || says != "nothing" {
		t.Errorf("%v %q", shows, says)
	}
}

// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

var (
	linkTag    = regexp.MustCompile(`(?is)<link\b[^>]*>`)
	scriptTag  = regexp.MustCompile(`(?is)<script\b[^>]*\bsrc\s*=[^>]*>`)
	stylesheet = regexp.MustCompile(`(?i)\brel\s*=\s*["']?[^"'>]*\bstylesheet\b`)
	reference  = regexp.MustCompile(`(?i)\s(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))`)
)

// welcomes are the pages a web server shows while nobody has given it any.
var welcomes = []struct {
	server string
	page   *regexp.Regexp
}{
	{"nginx", regexp.MustCompile(`(?i)<title>\s*Welcome to (?:nginx|OpenResty)!`)},
	{"Apache", regexp.MustCompile(`(?i)<title>\s*Apache2 [^<]*Default Page|<body>\s*(?:<h1>|<p>)?\s*It works!\s*(?:</h1>|</p>)?\s*</body>`)},
	{"Caddy", regexp.MustCompile(`(?i)<title>\s*Caddy works!`)},
}

// mostLookedUp is how many styles, and how many scripts, are asked for. It is about whether they come at all.
const mostLookedUp = 6

// MissingFromPage opens a page the way a visitor's browser does and says what does not come with it: none of its styles,
// none of its scripts, or the whole site, when a web server shows its own welcome page. An application in production often leaves its files to somebody else, and when nobody serves them
// everything looks well from outside but the page. One that is missing among others is the project's own affair. What
// cannot be found out is no finding.
func MissingFromPage(ctx context.Context, address string) string {
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	client := &http.Client{Timeout: 8 * time.Second}
	page, status, at := fetch(ctx, client, address, 512<<10)
	if status != http.StatusOK || !strings.Contains(strings.ToLower(page[:min(len(page), 4096)]), "<html") {
		return ""
	}
	for _, one := range welcomes {
		if one.page.MatchString(page) {
			return fmt.Sprintf("the page at %s is the welcome page of %s itself, so nobody gave it the files of the site", nonEmpty(at.Path, "/"), one.server)
		}
	}
	var styles []string
	for _, tag := range linkTag.FindAllString(page, -1) {
		if stylesheet.MatchString(tag) {
			styles = append(styles, tag)
		}
	}
	for _, kind := range []struct {
		name string
		tags []string
	}{{"styles", styles}, {"scripts", scriptTag.FindAllString(page, -1)}} {
		if first := noneComes(ctx, client, at, kind.tags); first != "" {
			return fmt.Sprintf("the page at %s comes, and none of its %s do: %s", nonEmpty(at.Path, "/"), kind.name, first)
		}
	}
	return ""
}

// ShowsPage reports whether a visitor who opens this address gets a page, and what they get instead.
func ShowsPage(ctx context.Context, address string) (bool, string) {
	page, status, _ := fetch(ctx, &http.Client{Timeout: 8 * time.Second}, address, 4096)
	switch {
	case status == 0:
		return false, "nothing"
	case status >= 400:
		return false, fmt.Sprintf("HTTP %d", status)
	case !strings.Contains(strings.ToLower(page), "<html") && !strings.Contains(strings.ToLower(page), "<!doctype"):
		return false, "something that is no page"
	}
	return true, ""
}

// noneComes says what became of the first of these files when not one of them could be had. Files of other addresses are
// left out: they are not what was deployed.
func noneComes(ctx context.Context, client *http.Client, page *url.URL, tags []string) string {
	first := ""
	for asked, tag := range tags {
		if asked == mostLookedUp {
			break
		}
		found := reference.FindStringSubmatch(tag)
		if found == nil {
			continue
		}
		file, err := page.Parse(strings.ReplaceAll(strings.TrimSpace(found[1]+found[2]+found[3]), "&amp;", "&"))
		if err != nil || file.Host != page.Host || !strings.HasPrefix(file.Scheme, "http") {
			continue
		}
		_, status, _ := fetch(ctx, client, file.String(), 1)
		if status < 400 { // it came, or nobody knows
			return ""
		}
		first = nonEmpty(first, fmt.Sprintf("%s answers with %d", file.Path, status))
	}
	return first
}

// fetch returns the beginning of what an address answers, its status, and where it was in the end. A status of 0 is no answer.
func fetch(ctx context.Context, client *http.Client, address string, most int64) (string, int, *url.URL) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return "", 0, nil
	}
	request.Header.Set("Accept", "text/html,*/*")
	response, err := client.Do(request)
	if err != nil {
		return "", 0, nil
	}
	defer func() { _ = response.Body.Close() }()
	start, _ := io.ReadAll(io.LimitReader(response.Body, most))
	return string(start), response.StatusCode, response.Request.URL
}

// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// Seen live: a build filled the disk, Docker stopped with everything that ran in it, and nobody was told why.
func TestNothingIsBuiltOnADiskThatIsAlmostFull(t *testing.T) {
	for _, one := range []struct {
		free       uint64
		err        error
		stop, warn bool
	}{
		{free: 1 << 30, stop: true},
		{free: 5 << 30, warn: true},
		{free: 50 << 30},
		{free: 0, err: errors.New("it cannot be measured")},
	} {
		stop, warn := room(one.free, one.err)
		if (stop != "") != one.stop || (warn != "") != one.warn {
			t.Errorf("%d bytes free: stop %q, warn %q", one.free, stop, warn)
		}
	}
	if stop, _ := room(1<<30+1<<29, nil); !strings.Contains(stop, "1.5 GB") || !strings.Contains(stop, "docker builder prune") {
		t.Errorf("said %q", stop)
	}
	if free, err := freeBytes(dockersDisk()); err != nil || free == 0 {
		t.Errorf("this computer's own disk: %d, %v", free, err)
	}
}

func TestAProjectWithAPageHasToShowIt(t *testing.T) {
	answer := http.StatusNotFound
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(answer) }))
	defer api.Close()
	site := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("<!doctype html><title>Board</title>"))
	}))
	defer site.Close()
	one, other := portOf(t, api.Listener.Addr().String()), portOf(t, site.Listener.Addr().String())
	x := testDelivery(t, t.TempDir(), deliverySpec{Kind: "compose", Page: true}, "stack.yaml")
	if said := x.withoutItsPage([]int{one}); !strings.Contains(said, "no address shows it") || !strings.Contains(said, "HTTP 404") {
		t.Errorf("said %q", said)
	}
	if said := x.withoutItsPage([]int{one, other}); said != "" {
		t.Errorf("one address is enough: %q", said)
	}
	if said := x.withoutItsPage(nil); said != "" {
		t.Errorf("without an address there is nothing to open: %q", said)
	}
	x.spec.Page = false
	if said := x.withoutItsPage([]int{one}); said != "" {
		t.Errorf("an API has no page: %q", said)
	}
	rows := composeRows(`[{"Name":"s-db-1","Service":"db","State":"running"},{"Name":"s-web-1","Service":"web","State":"running",
		"Publishers":[{"PublishedPort":8000,"Protocol":"tcp"},{"PublishedPort":8000,"Protocol":"tcp"},{"PublishedPort":53,"Protocol":"udp"}]}]`)
	if ports := portsOf(rows); len(ports) != 1 || ports[0] != 8000 {
		t.Errorf("ports %v", ports)
	}
}

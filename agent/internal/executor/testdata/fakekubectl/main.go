// SPDX-License-Identifier: Apache-2.0

// A stand-in for `kubectl`. It writes down every call with what it was given on its standard input, and answers from
// files beside it: `secret` is what an existing Secret looks like, `applied` what applying a manifest prints.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

func main() {
	self, _ := os.Executable()
	home := filepath.Dir(self)
	args := os.Args[1:]
	input := ""
	if slices.Contains(args, "-") {
		body, _ := io.ReadAll(os.Stdin)
		input = string(body)
	}
	call, _ := json.Marshal(map[string]any{"args": args, "stdin": input, "env": os.Environ()})
	log, err := os.OpenFile(filepath.Join(home, "calls.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		panic(err)
	}
	_, _ = log.Write(append(call, '\n'))
	_ = log.Close()

	answer := func(file, otherwise string) string {
		if body, err := os.ReadFile(filepath.Join(home, file)); err == nil {
			return string(body)
		}
		return otherwise
	}
	said := strings.Join(args, " ")
	switch {
	case strings.Contains(said, "current-context"):
		fmt.Println("shop-cluster")
	case strings.Contains(said, "get secret"):
		found := answer("secret", "")
		if found == "" {
			fmt.Fprintln(os.Stderr, `Error from server (NotFound): secrets "shop" not found`)
			os.Exit(1)
		}
		fmt.Print(found)
	case strings.Contains(said, "get namespace"):
		if answer("namespace", "") == "" {
			fmt.Fprintln(os.Stderr, `Error from server (NotFound): namespaces "shop" not found`)
			os.Exit(1)
		}
	case strings.Contains(said, "jsonpath={.spec.template.spec"):
		fmt.Print(answer("images", ""))
	case strings.HasSuffix(said, "-o json"):
		fmt.Print(answer("objects", ""))
	case args[0] == "delete" || strings.Contains(said, " delete "):
		fmt.Println("deleted")
	case input != "":
		fmt.Println("applied from standard input")
	case strings.Contains(said, "apply"):
		fmt.Println(answer("applied", "deployment.apps/web created"))
	}
}

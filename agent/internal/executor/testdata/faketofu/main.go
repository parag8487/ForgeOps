// SPDX-License-Identifier: Apache-2.0

// A stand-in for `tofu`. It writes down how it was called and answers like the real one, or fails where the file `fail`
// beside it says so. What it is told has to come from files, because the runner passes it almost no environment.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func main() {
	self, _ := os.Executable()
	home := filepath.Dir(self)
	call, _ := json.Marshal(map[string]any{"args": os.Args[1:], "env": os.Environ()})
	log, err := os.OpenFile(filepath.Join(home, "calls.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		panic(err)
	}
	_, _ = log.Write(append(call, '\n'))
	_ = log.Close()

	verb := os.Args[1]
	if failing, _ := os.ReadFile(filepath.Join(home, "fail")); verb == strings.TrimSpace(string(failing)) {
		fmt.Println("working on it")
		fmt.Fprintf(os.Stderr, "Error: %s did not work\n\n  on main.tf line 3: password %q is refused\n", verb, os.Getenv("TF_VAR_password"))
		os.Exit(1)
	}
	switch verb {
	case "version":
		fmt.Println(`{"terraform_version": "` + told(home, "version", "1.12.5") + `"}`)
	case "validate":
		said := told(home, "validate.json", `{"valid": true, "diagnostics": []}`)
		fmt.Println(said)
		if strings.Contains(said, `"valid": false`) {
			os.Exit(1)
		}
	case "plan":
		for _, arg := range os.Args {
			if path, ok := strings.CutPrefix(arg, "-out="); ok {
				_ = os.WriteFile(path, []byte("plan"), 0o600)
			}
		}
		fmt.Println("Plan: 2 to add, 0 to change, 0 to destroy.")
		os.Exit(2)
	case "apply":
		fmt.Println("aws_instance.app: Creating...")
		fmt.Println("Apply complete! Resources: 2 added, 0 changed, 0 destroyed.")
	case "state":
		fmt.Println(told(home, "state.json", `{"version": 4, "serial": 7, "resources": [{}, {}], "outputs": {"app_url": {"value": "http://203.0.113.9"}, `+
			`"ports": {"value": [80, 443]}, "db_password": {"value": "hunter2hunter2", "sensitive": true}}}`))
	case "show":
		fmt.Println(told(home, "show.json", "{}"))
	}
}

// told is what a test has put into a file beside the program.
func told(home, name, otherwise string) string {
	if body, err := os.ReadFile(filepath.Join(home, name)); err == nil {
		return string(body)
	}
	return otherwise
}

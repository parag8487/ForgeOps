// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"gopkg.in/yaml.v3"
)

// Which of the approved files a tool reads, decided from what is in them and never from a list of names.

var (
	firstFrom   = regexp.MustCompile(`(?i)\A(?:\s*(?:#[^\n]*|ARG\s[^\n]*)?\n)*\s*FROM\s+\S+`)
	composeKeys = []string{"version", "name", "include", "services", "networks", "volumes", "configs", "secrets", "models"}
	kustomNames = []string{"kustomization.yaml", "kustomization.yml", "kustomization"}
)

// inferKind works out how a file is delivered when nobody said.
func inferKind(path string) string {
	if strings.EqualFold(filepath.Base(path), "chart.yaml") {
		return "helm"
	}
	if isDockerfile(path) {
		return "docker"
	}
	if documents, err := documentKeys(path); err == nil && len(documents) == 1 && slices.Contains(documents[0], "services") && !slices.Contains(documents[0], "kind") {
		return "compose"
	}
	return "kubernetes"
}

// forTool keeps the approved files that the tool of this step reads itself. A plan also names what those are made from,
// such as the Dockerfile behind a Compose file: a person should see it before they confirm, and Compose would refuse it.
func (x *delivery) forTool(files []string) []string {
	reads := map[string]func(string) bool{"docker": isDockerfile, "compose": isComposeFile, "kubernetes": isManifest}[x.spec.Kind]
	if reads == nil {
		return files
	}
	var kept, beside []string
	for _, file := range files {
		if reads(file) {
			kept = append(kept, file)
		} else {
			beside = append(beside, x.shown(file))
		}
	}
	if len(kept) == 0 {
		// The tool itself says best what is wrong with them.
		return files
	}
	if len(beside) > 0 {
		x.say(10, "not handed to the tool, which does not read it: %s", strings.Join(beside, ", "))
	}
	return kept
}

// shown is a file as the user knows it: by its path in the project.
func (x *delivery) shown(path string) string {
	if relative, err := filepath.Rel(x.d.root, path); err == nil {
		return filepath.ToSlash(relative)
	}
	return path
}

func isDockerfile(path string) bool {
	base := strings.ToLower(filepath.Base(path))
	if strings.HasSuffix(base, "ignore") {
		return false
	}
	body, err := os.ReadFile(path)
	return err == nil && (strings.Contains(base, "dockerfile") || strings.Contains(base, "containerfile") || firstFrom.Match(body))
}

// isComposeFile is also true for one that only adds networks or an include, and for one that does not parse: Compose has
// to see that to say where it breaks.
func isComposeFile(path string) bool {
	documents, err := documentKeys(path)
	if err != nil {
		return isYAMLName(path)
	}
	return len(documents) > 0 && !slices.ContainsFunc(documents, func(keys []string) bool {
		return slices.ContainsFunc(keys, func(key string) bool {
			return !slices.Contains(composeKeys, key) && !strings.HasPrefix(key, "x-")
		})
	})
}

func isManifest(path string) bool {
	documents, err := documentKeys(path)
	if err != nil {
		return isYAMLName(path)
	}
	return isKustomization(path) || slices.ContainsFunc(documents, func(keys []string) bool { return slices.Contains(keys, "kind") })
}

func isKustomization(path string) bool {
	return slices.Contains(kustomNames, strings.ToLower(filepath.Base(path)))
}

func isYAMLName(path string) bool {
	return slices.Contains([]string{".yaml", ".yml", ".json"}, strings.ToLower(filepath.Ext(path)))
}

// documentKeys lists the top-level keys of every document in a file, leaving out the empty ones. Only the keys are read,
// because the values may carry tags that mean something to one tool only.
func documentKeys(path string) (documents [][]string, err error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer func() { _ = file.Close() }()
	decoder := yaml.NewDecoder(file)
	for {
		var node yaml.Node
		if err := decoder.Decode(&node); errors.Is(err, io.EOF) {
			return documents, nil
		} else if err != nil {
			return nil, err
		}
		if len(node.Content) == 0 || node.Content[0].Kind != yaml.MappingNode {
			continue
		}
		var keys []string
		for at := 0; at < len(node.Content[0].Content); at += 2 {
			keys = append(keys, node.Content[0].Content[at].Value)
		}
		documents = append(documents, keys)
	}
}

// manifestTarget is one `kubectl apply`: a file (`-f`) or a kustomization's directory (`-k`).
type manifestTarget struct{ flag, path string }

// manifestTargets says how the manifests are applied. A kustomization is applied as one, and what it refers to is part of
// it: a patch is not a workload, and a resource applied by itself would lack its patches.
func manifestTargets(files []string) []manifestTarget {
	covered := map[string]bool{}
	for _, file := range files {
		if isKustomization(file) {
			coverKustomization(filepath.Dir(file), covered)
		}
	}
	var targets []manifestTarget
	for _, file := range files {
		switch {
		case isKustomization(file):
			if directory := filepath.Dir(file); !covered[directory] {
				targets = append(targets, manifestTarget{"-k", directory})
			}
		case !covered[file]:
			targets = append(targets, manifestTarget{"-f", file})
		}
	}
	return targets
}

// coverKustomization marks everything that the kustomization in a directory refers to, through the ones it builds on.
func coverKustomization(directory string, covered map[string]bool) {
	entries, err := os.ReadDir(directory)
	if err != nil {
		return
	}
	for _, entry := range entries {
		if !isKustomization(entry.Name()) {
			continue
		}
		body, readErr := os.ReadFile(filepath.Join(directory, entry.Name()))
		var document yaml.Node
		if readErr != nil || yaml.Unmarshal(body, &document) != nil {
			return
		}
		for _, value := range scalars(&document) {
			path := filepath.Join(directory, filepath.FromSlash(value))
			info, statErr := os.Stat(path)
			if value == "" || statErr != nil || path == directory || covered[path] {
				continue
			}
			covered[path] = true
			if info.IsDir() {
				coverKustomization(path, covered)
			}
		}
	}
}

func scalars(node *yaml.Node) []string {
	if node.Kind == yaml.ScalarNode {
		return []string{node.Value}
	}
	var found []string
	for _, child := range node.Content {
		found = append(found, scalars(child)...)
	}
	return found
}

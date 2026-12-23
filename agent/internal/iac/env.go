// SPDX-License-Identifier: Apache-2.0
package iac

import (
	"os"
	"path/filepath"
	"strings"
)

// platformAllowlist contains environment variable keys that are always
// permitted through to the OpenTofu subprocess.
var platformAllowlist = []string{
	"PATH", "HOME", "USERPROFILE",
	"TMPDIR", "TEMP", "TMP",
	"SystemRoot", "SystemDrive", "ComSpec",
	"PATHEXT",           // Required on Windows for command/script extension resolution
	"RUNNER_TEMP",       // Required on GitHub Actions runners for tool wrappers (setup-opentofu)
	"RUNNER_TOOL_CACHE", // Required on GitHub Actions runners for tool wrappers (setup-opentofu)
	// The way out of a company network. Without it neither a provider nor a cloud can be reached from there.
	"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR",
}

// buildEnv returns the ONLY environment the tofu subprocess sees. Anything not
// on the allowlist is dropped, so provider credentials, LLM API keys, and CI
// secrets present in the agent's environment cannot leak into a plan, a log
// line, or a provider call (NFR-10, PRD §2.2 invariant 5).
func buildEnv(cfg TofuConfig, workdir string) []string {
	allow := make([]string, 0, len(platformAllowlist)+len(cfg.ExtraEnvAllow))
	allow = append(allow, platformAllowlist...)
	allow = append(allow, cfg.ExtraEnvAllow...)

	env := make([]string, 0, len(allow)+6)
	for _, k := range allow {
		if v, ok := os.LookupEnv(k); ok {
			env = append(env, k+"="+v)
		}
	}

	env = append(env, cfg.Env...)

	// Fixed automation keys that are always present. After the project's own, so no .env can change how the tool runs.
	env = append(env,
		"TF_IN_AUTOMATION=1",
		"TF_INPUT=0",
		"NO_COLOR=1",
		"TF_CLI_ARGS=",
	)

	if cfg.PluginCacheDir != "" {
		env = append(env, "TF_PLUGIN_CACHE_DIR="+cfg.PluginCacheDir)
	}

	data := cfg.DataDir
	if data == "" {
		data = filepath.Join(workdir, ".terraform")
	}
	env = append(env, "TF_DATA_DIR="+data)

	return env
}

// cloudPrefixes begin the variables the providers' own documentation names for credentials, projects and regions.
var cloudPrefixes = []string{
	"AWS_", "GOOGLE_", "GCLOUD_", "CLOUDSDK_", "ARM_", "AZURE_", "DIGITALOCEAN_", "HCLOUD_", "CLOUDFLARE_", "LINODE_",
	"VULTR_", "OCI_", "ALICLOUD_", "SCW_", "KUBE_", "KUBECONFIG", "TF_VAR_",
}

// IsCloudVariable reports whether a variable is meant for an infrastructure provider. An apply needs those, and only
// those: everything else in a shell or a .env file belongs to somebody else.
func IsCloudVariable(name string) bool {
	for _, prefix := range cloudPrefixes {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	// Where the command-line tools of Google Cloud and Azure keep a login on Windows.
	return name == "APPDATA" || name == "LOCALAPPDATA"
}

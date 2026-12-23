// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	s3types "github.com/aws/aws-sdk-go-v2/service/s3/types"
)

// ErrNothingThere means that nothing was ever made for this environment, or that it was taken down.
var ErrNothingThere = errors.New("cloud: there is nothing in this environment")

// StateKey is where one module's state for one environment is kept.
func StateKey(project, environment, directory string) string {
	return fmt.Sprintf("%s/%s/%s/terraform.tfstate", Slug(project), Slug(environment), nonEmpty(Slug(directory), "main"))
}

// Backend completes the S3 backend a module declares. The lock is S3's own, so no table is needed for it.
func (l Login) Backend(key string) []string {
	return []string{"bucket=" + l.StateBucket, "key=" + key, "region=" + nonEmpty(l.StateRegion, l.Region), "encrypt=true", "use_lockfile=true"}
}

// StateGone says whether the bucket for the state does not exist any more. A login that may not look at it does not know.
func (l Login) StateGone(ctx context.Context, cfg aws.Config) bool {
	at := cfg.Copy()
	at.Region = nonEmpty(l.StateRegion, cfg.Region)
	_, err := s3.NewFromConfig(at).HeadBucket(ctx, &s3.HeadBucketInput{Bucket: aws.String(l.StateBucket)})
	return has(err, "NoSuchBucket", "NotFound")
}

// ReadState fetches the state without OpenTofu, so that a computer that never deployed the project can look at it too.
func (l Login) ReadState(ctx context.Context, cfg aws.Config, key string) ([]byte, error) {
	at := cfg.Copy()
	at.Region = nonEmpty(l.StateRegion, cfg.Region)
	answer, err := s3.NewFromConfig(at).GetObject(ctx, &s3.GetObjectInput{Bucket: aws.String(l.StateBucket), Key: aws.String(key)})
	var missing *s3types.NoSuchKey
	if errors.As(err, &missing) || has(err, "NoSuchBucket", "NotFound") {
		return nil, ErrNothingThere
	}
	if err != nil {
		return nil, err
	}
	defer func() { _ = answer.Body.Close() }()
	return io.ReadAll(answer.Body)
}

type stateDocument struct {
	Version int `json:"version"`
	Outputs map[string]struct {
		Value     json.RawMessage `json:"value"`
		Sensitive bool            `json:"sensitive"`
	} `json:"outputs"`
	Resources []struct {
		Module    string `json:"module"`
		Mode      string `json:"mode"`
		Type      string `json:"type"`
		Name      string `json:"name"`
		Instances []struct {
			Index      any            `json:"index_key"`
			Attributes map[string]any `json:"attributes"`
		} `json:"instances"`
	} `json:"resources"`
}

func readState(document []byte) (stateDocument, error) {
	var state stateDocument
	if err := json.Unmarshal(document, &state); err != nil {
		return state, fmt.Errorf("the state could not be read: %w", err)
	}
	if state.Version != 4 {
		return state, fmt.Errorf("the state is in format %d, and this agent reads format 4. Update the agent", state.Version)
	}
	return state, nil
}

// StateResources are the resources a state knows, one for each copy.
func StateResources(document []byte) ([]planned, error) {
	state, err := readState(document)
	if err != nil {
		return nil, err
	}
	var all []planned
	for _, one := range state.Resources {
		if one.Mode != "managed" {
			continue
		}
		address := one.Type + "." + one.Name
		if one.Module != "" {
			address = one.Module + "." + address
		}
		for _, instance := range one.Instances {
			copied := planned{Address: address, Mode: one.Mode, Type: one.Type, Name: one.Name, Values: instance.Attributes}
			switch index := instance.Index.(type) {
			case string:
				copied.Address += fmt.Sprintf("[%q]", index)
			case float64:
				copied.Address += fmt.Sprintf("[%d]", int(index))
			}
			all = append(all, copied)
		}
	}
	return all, nil
}

// StateOutputs are what the module says about the result, without the secret ones.
func StateOutputs(document []byte) map[string]string {
	state, err := readState(document)
	if err != nil {
		return nil
	}
	outputs := map[string]string{}
	for name, output := range state.Outputs {
		if output.Sensitive {
			continue
		}
		var text string
		if json.Unmarshal(output.Value, &text) == nil {
			outputs[name] = text
			continue
		}
		var compact bytes.Buffer
		if json.Compact(&compact, output.Value) == nil {
			outputs[name] = compact.String()
		}
	}
	return outputs
}

// OtherEnvironments reports whether the project has something in another environment, which may run the same images.
func (l Login) OtherEnvironments(ctx context.Context, cfg aws.Config, project, but string) (bool, error) {
	at := cfg.Copy()
	at.Region = nonEmpty(l.StateRegion, cfg.Region)
	answer, err := s3.NewFromConfig(at).ListObjectsV2(ctx, &s3.ListObjectsV2Input{Bucket: aws.String(l.StateBucket), Prefix: aws.String(Slug(project) + "/")})
	if err != nil {
		return true, err
	}
	for _, one := range answer.Contents {
		key := aws.ToString(one.Key)
		if key == but {
			continue
		}
		if body, err := l.ReadState(ctx, cfg, key); err == nil {
			if left, err := StateResources(body); err != nil || len(left) > 0 {
				return true, nil
			}
		}
	}
	return false, nil
}

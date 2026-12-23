// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strings"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/ecr"
	ecrtypes "github.com/aws/aws-sdk-go-v2/service/ecr/types"
)

// Registry is the user's own image registry in the region.
type Registry struct {
	client *ecr.Client
	// Host is where the images are kept: 123456789012.dkr.ecr.eu-central-1.amazonaws.com.
	Host string
}

// NewRegistry names the registry without asking for anything.
func NewRegistry(cfg aws.Config, who Identity) *Registry {
	suffix := "amazonaws.com"
	if strings.HasPrefix(cfg.Region, "cn-") {
		suffix += ".cn"
	}
	host := fmt.Sprintf("%s.dkr.ecr.%s.%s", who.Account, cfg.Region, suffix)
	// For the tests, which push to a registry on this computer.
	if other := os.Getenv("FORGEOPS_ECR_HOST"); other != "" {
		host = other
	}
	return &Registry{client: ecr.NewFromConfig(cfg), Host: host}
}

var notInAName = regexp.MustCompile(`[^a-z0-9._-]+`)

// Slug is a name the way AWS takes it nearly everywhere.
func Slug(text string) string {
	return strings.Trim(notInAName.ReplaceAllString(strings.ToLower(text), "-"), "-._")
}

// Image is where one build of an image goes. The tag is made from the content, so a plan can name it before it is there,
// and the same code is never sent twice.
func (r *Registry) Image(project, name, contentID string) string {
	id := strings.TrimPrefix(contentID, "sha256:")
	if len(id) > 16 {
		id = id[:16]
	}
	return fmt.Sprintf("%s/%s/%s:%s", r.Host, Slug(project), Slug(name), id)
}

// Prepare makes the repository of an image if there is none: scanned when something arrives, and without piling up what
// nobody runs any more. `there` says that this very image is in it already.
func (r *Registry) Prepare(ctx context.Context, image string, tags map[string]string) (there bool, err error) {
	repository, tag, _ := cutLast(strings.TrimPrefix(image, r.Host+"/"), ":")
	name := aws.String(repository)
	_, err = r.client.DescribeRepositories(ctx, &ecr.DescribeRepositoriesInput{RepositoryNames: []string{repository}})
	var missing *ecrtypes.RepositoryNotFoundException
	if errors.As(err, &missing) {
		var labels []ecrtypes.Tag
		for key, value := range tags {
			labels = append(labels, ecrtypes.Tag{Key: aws.String(key), Value: aws.String(value)})
		}
		if _, err = r.client.CreateRepository(ctx, &ecr.CreateRepositoryInput{RepositoryName: name, Tags: labels,
			ImageScanningConfiguration: &ecrtypes.ImageScanningConfiguration{ScanOnPush: true}}); err != nil {
			return false, err
		}
		// Twenty versions to go back to. Older ones cost money and nobody returns to them.
		_, err = r.client.PutLifecyclePolicy(ctx, &ecr.PutLifecyclePolicyInput{RepositoryName: name, LifecyclePolicyText: aws.String(
			`{"rules":[{"rulePriority":1,"description":"keep the last 20 versions","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":20},"action":{"type":"expire"}}]}`)})
		return false, err
	}
	if err != nil {
		return false, err
	}
	return r.has(ctx, repository, tag)
}

// Has reports whether an image is still there, to go back to it.
func (r *Registry) Has(ctx context.Context, image string) (bool, error) {
	repository, tag, _ := cutLast(strings.TrimPrefix(image, r.Host+"/"), ":")
	return r.has(ctx, repository, tag)
}

func (r *Registry) has(ctx context.Context, repository, tag string) (bool, error) {
	found, err := r.client.DescribeImages(ctx, &ecr.DescribeImagesInput{RepositoryName: aws.String(repository), ImageIds: []ecrtypes.ImageIdentifier{{ImageTag: aws.String(tag)}}})
	if has(err, "ImageNotFoundException", "RepositoryNotFoundException") {
		return false, nil
	}
	return err == nil && len(found.ImageDetails) > 0, err
}

// Password is what Docker signs in with. It is good for twelve hours, and is given to one command.
func (r *Registry) Password(ctx context.Context) (user, password string, err error) {
	answer, err := r.client.GetAuthorizationToken(ctx, &ecr.GetAuthorizationTokenInput{})
	if err != nil {
		return "", "", err
	}
	if len(answer.AuthorizationData) == 0 {
		return "", "", errors.New("the registry gave no sign-in")
	}
	decoded, err := base64.StdEncoding.DecodeString(aws.ToString(answer.AuthorizationData[0].AuthorizationToken))
	if err != nil {
		return "", "", err
	}
	user, password, _ = strings.Cut(string(decoded), ":")
	return user, password, nil
}

// Remove deletes the repositories of a project with everything in them.
func (r *Registry) Remove(ctx context.Context, project string) ([]string, error) {
	var gone []string
	pages := ecr.NewDescribeRepositoriesPaginator(r.client, &ecr.DescribeRepositoriesInput{})
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if err != nil {
			return gone, err
		}
		for _, one := range page.Repositories {
			name := aws.ToString(one.RepositoryName)
			if !strings.HasPrefix(name, Slug(project)+"/") {
				continue
			}
			if _, err := r.client.DeleteRepository(ctx, &ecr.DeleteRepositoryInput{RepositoryName: one.RepositoryName, Force: true}); err != nil {
				return gone, err
			}
			gone = append(gone, name)
		}
	}
	return gone, nil
}

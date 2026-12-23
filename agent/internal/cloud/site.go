// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"crypto/md5" //nolint:gosec // S3 names the content of an object by it; nothing is protected with it
	"encoding/hex"
	"fmt"
	"io/fs"
	"mime"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/cloudfront"
	cftypes "github.com/aws/aws-sdk-go-v2/service/cloudfront/types"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"golang.org/x/sync/errgroup"
)

// The names bundlers give to files that never change under the same name: main.3f9ab21c.js, index-BxK3f9aZ.css.
var hashed = regexp.MustCompile(`[.-][A-Za-z0-9_-]{8,}\.(?:js|mjs|css|woff2?|png|jpe?g|webp|avif|svg|gif|ico|map)$`)

// PublishSite sends the files of a website to a bucket: only what is new or different, the pages last, so nobody gets a
// page whose files are not there yet. A page that is gone here is removed there. Files that only old pages use stay, because
// somebody may still have such a page open.
func PublishSite(ctx context.Context, cfg aws.Config, directory, bucket, distribution string, say func(string)) (sent int, err error) {
	client := s3.NewFromConfig(cfg)
	there := map[string]string{}
	pages := s3.NewListObjectsV2Paginator(client, &s3.ListObjectsV2Input{Bucket: aws.String(bucket)})
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if err != nil {
			return 0, err
		}
		for _, one := range page.Contents {
			there[aws.ToString(one.Key)] = strings.Trim(aws.ToString(one.ETag), `"`)
		}
	}
	var assets, documents []string
	local := map[string]bool{}
	err = filepath.WalkDir(directory, func(file string, entry fs.DirEntry, err error) error {
		if err != nil || entry.IsDir() {
			return err
		}
		relative, err := filepath.Rel(directory, file)
		if err != nil {
			return err
		}
		key := filepath.ToSlash(relative)
		local[key] = true
		if isDocument(key) {
			documents = append(documents, key)
		} else {
			assets = append(assets, key)
		}
		return nil
	})
	if err != nil {
		return 0, err
	}
	if len(local) == 0 {
		return 0, fmt.Errorf("there is not one file in %s, so there is no website to publish", directory)
	}
	send := func(keys []string) error {
		group, ctx := errgroup.WithContext(ctx)
		group.SetLimit(8)
		for _, key := range keys {
			body, err := os.ReadFile(filepath.Join(directory, filepath.FromSlash(key))) //nolint:gosec // inside the site's directory
			if err != nil {
				return err
			}
			sum := md5.Sum(body) //nolint:gosec // see above
			if there[key] == hex.EncodeToString(sum[:]) {
				continue
			}
			sent++
			group.Go(func() error {
				_, err := client.PutObject(ctx, &s3.PutObjectInput{Bucket: aws.String(bucket), Key: aws.String(key), Body: strings.NewReader(string(body)),
					ContentType: aws.String(contentType(key)), CacheControl: aws.String(cacheControl(key))})
				return err
			})
		}
		return group.Wait()
	}
	if err := send(assets); err != nil {
		return sent, err
	}
	if err := send(documents); err != nil {
		return sent, err
	}
	removed := 0
	for key := range there {
		if isDocument(key) && !local[key] {
			if _, err := client.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: aws.String(bucket), Key: aws.String(key)}); err != nil {
				return sent, err
			}
			removed++
		}
	}
	say(fmt.Sprintf("%d of %d files sent to %s, %d page(s) removed", sent, len(local), bucket, removed))
	if distribution != "" && sent+removed > 0 {
		if _, err := cloudfront.NewFromConfig(cfg).CreateInvalidation(ctx, &cloudfront.CreateInvalidationInput{DistributionId: aws.String(distribution),
			InvalidationBatch: &cftypes.InvalidationBatch{CallerReference: aws.String(fmt.Sprintf("forgeops-%d", time.Now().UnixNano())),
				Paths: &cftypes.Paths{Quantity: aws.Int32(1), Items: []string{"/*"}}}}); err != nil {
			return sent, err
		}
		say("CloudFront was told that there is a new version")
	}
	return sent, nil
}

func isDocument(key string) bool {
	switch strings.ToLower(path.Ext(key)) {
	case ".html", ".htm", "":
		return true
	}
	return false
}

func cacheControl(key string) string {
	switch {
	case hashed.MatchString(key) || strings.Contains(key, "_next/static/"):
		return "public, max-age=31536000, immutable"
	case isDocument(key) || strings.HasSuffix(key, ".json") || strings.HasSuffix(key, ".xml") || strings.HasSuffix(key, ".txt") || strings.HasSuffix(key, "sw.js"):
		return "public, max-age=0, must-revalidate"
	default:
		return "public, max-age=3600"
	}
}

// What Windows says about an extension comes from its registry, where other programs have changed it.
var contentTypes = map[string]string{
	".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
	".mjs": "text/javascript; charset=utf-8", ".json": "application/json", ".map": "application/json", ".webmanifest": "application/manifest+json",
	".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
	".avif": "image/avif", ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
	".xml": "application/xml", ".txt": "text/plain; charset=utf-8", ".pdf": "application/pdf", ".wasm": "application/wasm", ".mp4": "video/mp4",
}

func contentType(key string) string {
	extension := strings.ToLower(path.Ext(key))
	if known := contentTypes[extension]; known != "" {
		return known
	}
	if extension == "" {
		return contentTypes[".html"]
	}
	return nonEmpty(mime.TypeByExtension(extension), "application/octet-stream")
}

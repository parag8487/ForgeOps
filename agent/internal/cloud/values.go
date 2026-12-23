// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"sort"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/ssm"
	ssmtypes "github.com/aws/aws-sdk-go-v2/service/ssm/types"
)

// ValuesPath is where the values of one environment are kept in SSM Parameter Store.
func ValuesPath(project, environment string) string {
	return "/forgeops/" + Slug(project) + "/" + Slug(environment)
}

// KeepValues puts the values an application needs into Parameter Store, encrypted, so that they are in no file and in no
// state. It returns the names of the ones that are new or different: what runs already has read the old ones. Without
// `write` it only looks.
func KeepValues(ctx context.Context, cfg aws.Config, path string, values map[string]string, write bool) ([]string, error) {
	client := ssm.NewFromConfig(cfg)
	names := make([]string, 0, len(values))
	for name := range values {
		names = append(names, name)
	}
	sort.Strings(names)
	now := map[string]string{}
	pages := ssm.NewGetParametersByPathPaginator(client, &ssm.GetParametersByPathInput{Path: aws.String(path), WithDecryption: aws.Bool(true)})
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if err != nil {
			if Denied(err) { // it may write and not read, and then everything counts as changed
				break
			}
			return nil, err
		}
		for _, one := range page.Parameters {
			now[aws.ToString(one.Name)] = aws.ToString(one.Value)
		}
	}
	changed := []string{}
	for _, name := range names {
		full := path + "/" + name
		if kept, ok := now[full]; ok && kept == values[name] {
			continue
		}
		if write {
			if _, err := client.PutParameter(ctx, &ssm.PutParameterInput{Name: aws.String(full), Value: aws.String(values[name]),
				Type: ssmtypes.ParameterTypeSecureString, Overwrite: aws.Bool(true)}); err != nil {
				return changed, err
			}
		}
		changed = append(changed, name)
	}
	return changed, nil
}

// ForgetValues removes them again.
func ForgetValues(ctx context.Context, cfg aws.Config, path string) error {
	client := ssm.NewFromConfig(cfg)
	pages := ssm.NewGetParametersByPathPaginator(client, &ssm.GetParametersByPathInput{Path: aws.String(path)})
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if err != nil {
			return err
		}
		var names []string
		for _, one := range page.Parameters {
			names = append(names, aws.ToString(one.Name))
		}
		if len(names) > 0 {
			if _, err := client.DeleteParameters(ctx, &ssm.DeleteParametersInput{Names: names}); err != nil {
				return err
			}
		}
	}
	return nil
}

// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/pricing"
	pricingtypes "github.com/aws/aws-sdk-go-v2/service/pricing/types"
)

// Price names one thing in AWS's price list. Usage is the usage type without the region in front of it, which is the one
// name in the list that says exactly what is billed.
type Price struct {
	Service string
	Usage   string
	Match   map[string]string
	// Global is for what costs the same everywhere and is listed without a region.
	Global bool
}

// ErrNoPrice means that the list has no such entry, for example because the region does not offer it.
var ErrNoPrice = errors.New("cloud: the price list has no such entry")

// Prices asks AWS's own price list for on-demand prices in US dollars.
type Prices struct {
	client *pricing.Client
	region string
	public string // where the lists are that need no login, or empty

	mu    sync.Mutex
	known map[string]float64
}

// NewPrices reads the prices of the login's region.
func NewPrices(cfg aws.Config) *Prices {
	region := cfg.Region
	at := cfg.Copy()
	// The list is served from a few regions only, and is the same in each.
	switch {
	case strings.HasPrefix(region, "ap-"):
		at.Region = "ap-south-1"
	case strings.HasPrefix(region, "eu-"):
		at.Region = "eu-central-1"
	case strings.HasPrefix(region, "cn-"):
		at.Region = "cn-northwest-1"
	default:
		at.Region = "us-east-1"
	}
	public := nonEmpty(aws.ToString(cfg.BaseEndpoint), "https://pricing.us-east-1.amazonaws.com")
	if at.Region == "cn-northwest-1" {
		public = ""
	}
	return &Prices{client: pricing.NewFromConfig(at), region: region, public: public, known: map[string]float64{}}
}

// `APS3-InstanceUsage:...`, `ap-south-1-KMS-Keys`, and nothing at all in the oldest region.
var regionPrefix = regexp.MustCompile(`^(?:[A-Z]{2,4}\d?|[a-z]{2}-[a-z]+-\d)-`)

// Of returns what one unit costs in the login's region. A free first tier is skipped: it says nothing about what comes
// after it.
func (p *Prices) Of(ctx context.Context, item Price) (float64, error) {
	encoded, _ := json.Marshal(item)
	key := string(encoded)
	p.mu.Lock()
	amount, known := p.known[key]
	p.mu.Unlock()
	if known {
		return amount, nil
	}
	region := p.region
	if item.Global {
		region = ""
	}
	found := false
	err := p.each(ctx, item, region, func(_ string, dollars float64) bool {
		amount, found = dollars, true
		return false
	})
	if err != nil {
		return 0, err
	}
	if !found {
		return 0, ErrNoPrice
	}
	p.mu.Lock()
	p.known[key] = amount
	p.mu.Unlock()
	return amount, nil
}

// ByRegion returns what one unit costs in every region that has it.
func (p *Prices) ByRegion(ctx context.Context, item Price) (map[string]float64, error) {
	found := map[string]float64{}
	err := p.each(ctx, item, "", func(region string, dollars float64) bool {
		if region != "" && found[region] == 0 {
			found[region] = dollars
		}
		return true
	})
	return found, err
}

// each goes through the entries for one item until `next` has seen enough.
func (p *Prices) each(ctx context.Context, item Price, region string, next func(region string, dollars float64) bool) error {
	match := func(field, value string, how pricingtypes.FilterType) pricingtypes.Filter {
		return pricingtypes.Filter{Field: aws.String(field), Value: aws.String(value), Type: how}
	}
	filters := []pricingtypes.Filter{match("usagetype", item.Usage, pricingtypes.FilterTypeContains)}
	if region != "" {
		filters = append(filters, match("regionCode", region, pricingtypes.FilterTypeTermMatch))
	}
	for field, value := range item.Match {
		filters = append(filters, match(field, value, pricingtypes.FilterTypeTermMatch))
	}
	pages := pricing.NewGetProductsPaginator(p.client, &pricing.GetProductsInput{ServiceCode: aws.String(item.Service), Filters: filters})
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if Denied(err) && p.public != "" {
			return p.fromPublic(ctx, item, region, next, err)
		}
		if err != nil {
			return err
		}
		for _, entry := range page.PriceList {
			if where, dollars, ok := onDemand(entry, item.Usage); ok && !next(where, dollars) {
				return nil
			}
		}
	}
	return nil
}

// fromPublic looks in the lists that AWS publishes for everybody. There is one file for each service and region.
func (p *Prices) fromPublic(ctx context.Context, item Price, region string, next func(string, float64) bool, refused error) error {
	switch {
	case item.Service == "AmazonEC2": // hundreds of megabytes. What stays without a price is said where it is missing
		return nil
	case region == "" && !item.Global: // every region in one file, only to compare them
		return nil
	case region != "":
		region += "/"
	}
	entries, err := readPublic(ctx, p.public+"/offers/v1.0/aws/"+item.Service+"/current/"+region+"index.json")
	if err != nil {
		return refused
	}
	for _, one := range entries {
		fits := one.of(item.Usage)
		for field, value := range item.Match {
			fits = fits && one.attributes[field] == value
		}
		if fits && !next(one.attributes["regionCode"], one.dollars) {
			return nil
		}
	}
	return nil
}

type publicPrice struct {
	attributes map[string]string
	dollars    float64
}

func (one publicPrice) of(usage string) bool { return isUsage(one.attributes["usagetype"], usage) }

// publicList is one file, kept for a day because some have many megabytes.
type publicList struct {
	lock    sync.Mutex
	read    time.Time
	entries []publicPrice
}

var publicLists sync.Map

// mostOfAList is more than the largest list that is asked for, and less than a computer would notice.
const mostOfAList = 80 << 20

func readPublic(ctx context.Context, address string) ([]publicPrice, error) {
	kept, _ := publicLists.LoadOrStore(address, &publicList{})
	list := kept.(*publicList)
	list.lock.Lock()
	defer list.lock.Unlock()
	if time.Since(list.read) < 24*time.Hour {
		return list.entries, nil
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return nil, err
	}
	answer, err := (&http.Client{Timeout: time.Minute}).Do(request)
	if err != nil {
		return nil, err
	}
	defer func() { _ = answer.Body.Close() }()
	if answer.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("the public price list answered %d", answer.StatusCode)
	}
	var listed struct {
		Products map[string]struct {
			Attributes map[string]string `json:"attributes"`
		} `json:"products"`
		Terms struct {
			OnDemand map[string]map[string]priceTerm `json:"OnDemand"`
		} `json:"terms"`
	}
	if err := json.NewDecoder(io.LimitReader(answer.Body, mostOfAList)).Decode(&listed); err != nil {
		return nil, err
	}
	list.entries = nil
	for number, product := range listed.Products {
		if dollars, ok := firstPaidTier(listed.Terms.OnDemand[number]); ok {
			list.entries = append(list.entries, publicPrice{attributes: product.Attributes, dollars: dollars})
		}
	}
	list.read = time.Now()
	return list.entries, nil
}

// priceTerm is what is agreed on for one product, in the login's list and in the public one.
type priceTerm struct {
	Dimensions map[string]struct {
		From    string            `json:"beginRange"`
		PerUnit map[string]string `json:"pricePerUnit"`
	} `json:"priceDimensions"`
}

func isUsage(name, usage string) bool {
	return name == usage || regionPrefix.ReplaceAllString(name, "") == usage
}

func onDemand(entry, usage string) (region string, dollars float64, ok bool) {
	var listed struct {
		Product struct {
			Attributes map[string]string `json:"attributes"`
		} `json:"product"`
		Terms struct {
			OnDemand map[string]priceTerm `json:"OnDemand"`
		} `json:"terms"`
	}
	if json.Unmarshal([]byte(entry), &listed) != nil || !isUsage(listed.Product.Attributes["usagetype"], usage) {
		return "", 0, false
	}
	dollars, ok = firstPaidTier(listed.Terms.OnDemand)
	return listed.Product.Attributes["regionCode"], dollars, ok
}

func firstPaidTier(terms map[string]priceTerm) (dollars float64, ok bool) {
	best, lowest, found := 0.0, 0.0, false
	for _, term := range terms {
		for _, tier := range term.Dimensions {
			amount, err := strconv.ParseFloat(tier.PerUnit["USD"], 64)
			from, _ := strconv.ParseFloat(tier.From, 64)
			if err == nil && amount > 0 && (!found || from < lowest) {
				best, lowest, found = amount, from, true
			}
		}
	}
	return best, found
}

// SheetPrice is one line of the sheet an engineer plans with.
type SheetPrice struct {
	What    string  `json:"what"`
	Unit    string  `json:"unit"`
	Dollars float64 `json:"dollars"`
}

const hoursPerMonth = 730

// priceSheet has the building blocks nearly every design is made of, so that a design is compared by what it costs in this
// region and not by what somebody remembers.
func priceSheet(ctx context.Context, prices *Prices) ([]SheetPrice, error) {
	linux := func(kind string) Price { return virtualMachine(kind) }
	month := func(what string, item Price, times float64) sheetLine {
		return sheetLine{what: what, unit: "month", item: item, times: times}
	}
	lines := []sheetLine{
		month("Fargate task, 0.25 vCPU and 0.5 GB, ARM: the vCPU part", fargate("ARM64", "vCPU-Hours:perCPU"), 0.25*hoursPerMonth),
		month("Fargate task, 0.25 vCPU and 0.5 GB, ARM: the memory part", fargate("ARM64", "GB-Hours"), 0.5*hoursPerMonth),
		month("Fargate, 1 vCPU, x86", fargate("X86_64", "vCPU-Hours:perCPU"), hoursPerMonth),
		month("Fargate, 1 GB of memory, x86", fargate("X86_64", "GB-Hours"), hoursPerMonth),
		month("application load balancer, before traffic", loadBalancer("application"), hoursPerMonth),
		month("one public IPv4 address", publicAddress, hoursPerMonth),
		month("NAT gateway, before traffic", natGateway, hoursPerMonth),
		month("virtual machine t4g.micro (2 vCPU, 1 GB)", linux("t4g.micro"), hoursPerMonth),
		month("virtual machine t4g.small (2 vCPU, 2 GB)", linux("t4g.small"), hoursPerMonth),
		month("virtual machine t4g.medium (2 vCPU, 4 GB)", linux("t4g.medium"), hoursPerMonth),
		{what: "disk (gp3)", unit: "GB and month", item: Price{Service: "AmazonEC2", Usage: "EBS:VolumeUsage.gp3"}, times: 1},
		month("PostgreSQL on RDS, db.t4g.micro, one zone", database("postgres", "db.t4g.micro", false), hoursPerMonth),
		month("PostgreSQL on RDS, db.t4g.small, two zones", database("postgres", "db.t4g.small", true), hoursPerMonth),
		{what: "Aurora Serverless v2", unit: "capacity unit and hour", item: Price{Service: "AmazonRDS", Usage: "Aurora:ServerlessV2Usage", Match: map[string]string{"databaseEngine": "Aurora PostgreSQL"}}, times: 1},
		month("Redis on ElastiCache, cache.t4g.micro", cache("redis", "cache.t4g.micro"), hoursPerMonth),
		{what: "Lambda, ARM", unit: "million GB-seconds", item: Price{Service: "AWSLambda", Usage: "Lambda-GB-Second-ARM"}, times: 1e6},
		{what: "S3", unit: "GB and month", item: Price{Service: "AmazonS3", Usage: "TimedStorage-ByteHrs"}, times: 1},
		month("Kubernetes control plane (EKS)", kubernetes, hoursPerMonth),
	}
	sheet, failure := make([]SheetPrice, len(lines)), error(nil)
	var lock sync.Mutex
	var group sync.WaitGroup
	for at, line := range lines {
		group.Add(1)
		go func() {
			defer group.Done()
			amount, err := prices.Of(ctx, line.item)
			if err != nil {
				if !errors.Is(err, ErrNoPrice) {
					lock.Lock()
					failure = err
					lock.Unlock()
				}
				return
			}
			sheet[at] = SheetPrice{What: line.what, Unit: line.unit, Dollars: round(amount * line.times)}
		}()
	}
	group.Wait()
	kept := []SheetPrice{}
	for _, line := range sheet {
		if line.What != "" {
			kept = append(kept, line)
		}
	}
	return kept, failure
}

type sheetLine struct {
	what, unit string
	item       Price
	times      float64
}

func round(amount float64) float64 { return float64(int64(amount*100+0.5)) / 100 }

// ── the entries the estimate and the sheet share ─────────────────────────────

var (
	publicAddress = Price{Service: "AmazonVPC", Usage: "PublicIPv4:InUseAddress"}
	natGateway    = Price{Service: "AmazonEC2", Usage: "NatGateway-Hours"}
	kubernetes    = Price{Service: "AmazonEKS", Usage: "AmazonEKS-Hours:perCluster"}
)

func fargate(architecture, unit string) Price {
	if strings.EqualFold(architecture, "ARM64") {
		unit = "ARM-" + unit
	}
	return Price{Service: "AmazonECS", Usage: "Fargate-" + unit}
}

func loadBalancer(kind string) Price {
	return Price{Service: "AWSELB", Usage: "LoadBalancerUsage", Match: map[string]string{"operation": "LoadBalancing:" + strings.ToUpper(kind[:1]) + kind[1:]}}
}

func virtualMachine(kind string) Price {
	return Price{Service: "AmazonEC2", Usage: "BoxUsage:" + kind, Match: map[string]string{
		"operatingSystem": "Linux", "preInstalledSw": "NA", "tenancy": "Shared", "capacitystatus": "Used"}}
}

var engines = map[string]string{
	"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB", "aurora-postgresql": "Aurora PostgreSQL", "aurora-mysql": "Aurora MySQL",
}

func database(engine, class string, twoZones bool) Price {
	usage := "InstanceUsage:"
	if twoZones {
		usage = "Multi-AZUsage:"
	}
	return Price{Service: "AmazonRDS", Usage: usage + class, Match: map[string]string{"databaseEngine": engines[engine]}}
}

func cache(engine, node string) Price {
	name := map[string]string{"redis": "Redis", "memcached": "Memcached", "valkey": "Valkey"}[engine]
	return Price{Service: "AmazonElastiCache", Usage: "NodeUsage:" + node, Match: map[string]string{"cacheEngine": name}}
}

package probe

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"supervisor/internal/config"
	"supervisor/internal/metric"
	"supervisor/internal/scribe"
	"supervisor/internal/testutil"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

func TestProbeUtilLeader_Elected(t *testing.T) {
	now := time.Now()
	ttl := 30 * time.Second
	lease := func(host string) leaderLease {
		return leaderLease{Host: host, Epoch: 1}
	}
	tests := []struct {
		name           string
		eligible       []string
		candidates     map[string]time.Time
		lease          leaderLease
		leaseArrived   time.Time
		expectedLeader string
		expectedError  bool
	}{
		{
			name:           "nobody_standing",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{},
			expectedLeader: "",
			expectedError:  false,
		},
		{
			name:           "lowest_fresh_candidate_without_a_lease",
			eligible:       []string{"max", "mad", "meg"},
			candidates:     map[string]time.Time{"meg": now, "max": now, "mad": now},
			expectedLeader: "mad",
			expectedError:  false,
		},
		{
			name:           "candidate_unheard_for_the_ttl_is_passed_over",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{"mad": now.Add(-time.Minute), "max": now},
			expectedLeader: "max",
			expectedError:  false,
		},
		{
			name:           "ineligible_candidate_without_a_lease_is_ignored",
			eligible:       []string{"max"},
			candidates:     map[string]time.Time{"mad": now, "max": now},
			expectedLeader: "max",
			expectedError:  false,
		},
		{
			name:           "incumbent_lease_holds_against_a_lower_newcomer",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{"mad": now, "max": now},
			lease:          lease("max"),
			leaseArrived:   now.Add(-5 * time.Second),
			expectedLeader: "max",
			expectedError:  false,
		},
		{
			name:           "incumbent_holds_even_when_this_config_no_longer_names_it",
			eligible:       []string{"max"},
			candidates:     map[string]time.Time{"mad": now, "max": now},
			lease:          lease("mad"),
			leaseArrived:   now,
			expectedLeader: "mad",
			expectedError:  false,
		},
		{
			name:           "lease_unheard_for_the_ttl_falls_back_to_the_lowest",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{"mad": now, "max": now},
			lease:          lease("max"),
			leaseArrived:   now.Add(-time.Minute),
			expectedLeader: "mad",
			expectedError:  false,
		},
		{
			name:           "lease_of_a_departed_candidate_is_ignored",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{"max": now},
			lease:          lease("mad"),
			leaseArrived:   now,
			expectedLeader: "max",
			expectedError:  false,
		},
		{
			name:           "lease_with_no_host_is_no_lease",
			eligible:       []string{"mad", "max"},
			candidates:     map[string]time.Time{"mad": now, "max": now},
			lease:          leaderLease{},
			leaseArrived:   now,
			expectedLeader: "mad",
			expectedError:  false,
		},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			if leader := leaderElected(testCase.eligible, testCase.candidates, testCase.lease, testCase.leaseArrived, now, ttl); leader != testCase.expectedLeader {
				t.Errorf("leader: got %q want %q", leader, testCase.expectedLeader)
			}
		})
	}
}

func TestProbeUtilLeader_FreshnessIgnoresTheSendersClock(t *testing.T) {
	tests := []struct {
		name            string
		timestampOffset time.Duration
		expectedError   bool
	}{
		{name: "sender_an_hour_ahead", timestampOffset: time.Hour, expectedError: false},
		{name: "sender_an_hour_behind", timestampOffset: -time.Hour, expectedError: false},
		{name: "sender_in_step", timestampOffset: 0, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "alpha")
			payload, _ := json.Marshal(leaderCandidacy{Host: "bravo", RenewedTS: time.Now().Add(testCase.timestampOffset).Format(time.RFC3339Nano)})
			campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.candidateTopic("bravo"), payload: payload})
			if leader := leaderElected([]string{"bravo"}, campaign.candidates, leaderLease{}, time.Time{}, time.Now(), campaign.timing.ttl); leader != "bravo" {
				t.Errorf("leader: got %q want bravo, a renewal that just arrived is fresh whatever it is stamped", leader)
			}
		})
	}
}

func TestProbeUtilLeader_ClaimAcrossAReattachIsDiscarded(t *testing.T) {
	tests := []struct {
		name            string
		reattach        bool
		expectedLeading bool
		expectedError   bool
	}{
		{name: "claim_acknowledged_in_the_same_session_leads", reattach: false, expectedLeading: true, expectedError: false},
		{name: "claim_acknowledged_after_a_reattach_is_discarded", reattach: true, expectedLeading: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
			now := time.Now()
			campaign.attached, campaign.standing, campaign.lastAck, campaign.heardSelf = true, true, now, now
			campaign.candidates["alpha"] = now
			campaign.electedFrom = now.Add(-campaign.timing.settle - time.Second)
			stub := campaign.client.(*leaderStubClient)
			stub.onPublish = func(topic string) func() {
				if topic != campaign.election.leaseTopic() || !testCase.reattach {
					return nil
				}
				return func() {
					campaign.mutex.Lock()
					campaign.generation++
					campaign.mutex.Unlock()
				}
			}
			campaign.evaluate(now)
			if leading, _ := campaign.holding(time.Now()); leading != testCase.expectedLeading {
				t.Errorf("leading: got %v want %v", leading, testCase.expectedLeading)
			}
		})
	}
}

func TestProbeUtilLeader_UnfitHostWithdrawsAndYields(t *testing.T) {
	tests := []struct {
		name          string
		eligible      []string
		alive         bool
		expectedError bool
	}{
		{name: "config_no_longer_names_the_holder", eligible: []string{"bravo"}, alive: true, expectedError: false},
		{name: "holder_poll_loop_stalled", eligible: []string{"alpha", "bravo"}, alive: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign(testCase.eligible, "alpha")
			campaign.election.alive = func() bool { return testCase.alive }
			now := time.Now()
			campaign.attached, campaign.standing, campaign.leading = true, true, true
			campaign.lastAck, campaign.lastLease, campaign.epoch = now, now, 1
			campaign.lease, campaign.leaseArrived = leaderLease{Host: "alpha", Epoch: 1}, now
			campaign.candidates["alpha"] = now
			if leading, _ := campaign.holding(now); !leading {
				t.Fatalf("setup leading: got false want true")
			}
			campaign.tick(now)
			stub := campaign.client.(*leaderStubClient)
			if !stub.published(campaign.election.candidateTopic("alpha"), "") {
				t.Errorf("candidacy: got %v want an empty retained candidacy published", stub.publishes())
			}
			if leading, _ := campaign.holding(time.Now()); leading {
				t.Errorf("leading: got true want false once unfit")
			}
			campaign.tick(time.Now())
			if count := stub.count(campaign.election.candidateTopic("alpha")); count != 1 {
				t.Errorf("withdrawals: got %d want 1, an unfit host withdraws once rather than every tick", count)
			}
		})
	}
}

func TestProbeUtilLeader_TickAfterResignationIsInert(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.attached, campaign.standing = true, true
	campaign.stopping.Store(true)
	campaign.tick(time.Now())
	campaign.attach(campaign.client)
	if publishes := campaign.client.(*leaderStubClient).publishes(); len(publishes) != 0 {
		t.Errorf("publishes: got %v want none once resignation has begun", publishes)
	}
}

func TestProbeUtilLeader_VacantClusterMarksPresenceOffline(t *testing.T) {
	tests := []struct {
		name            string
		otherLease      bool
		attachedFor     time.Duration
		expectedOffline bool
		expectedError   bool
	}{
		{name: "nobody_holds_after_the_settle", otherLease: false, attachedFor: time.Minute, expectedOffline: true, expectedError: false},
		{name: "another_host_holds_a_fresh_lease", otherLease: true, attachedFor: time.Minute, expectedOffline: false, expectedError: false},
		{name: "still_settling_after_attach", otherLease: false, attachedFor: 100 * time.Millisecond, expectedOffline: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "bravo")
			campaign.election.presence = "test/presence"
			now := time.Now()
			campaign.attached, campaign.attachedAt = true, now.Add(-testCase.attachedFor)
			if testCase.otherLease {
				campaign.candidates["alpha"] = now
				campaign.lease, campaign.leaseArrived = leaderLease{Host: "alpha", Epoch: 1}, now
			}
			campaign.tick(now)
			campaign.tick(now)
			stub := campaign.client.(*leaderStubClient)
			if offline := stub.published("test/presence", metric.AvailabilityOffline); offline != testCase.expectedOffline {
				t.Errorf("offline: got %v want %v, publishes %v", offline, testCase.expectedOffline, stub.publishes())
			}
			if testCase.expectedOffline && stub.count("test/presence") != 1 {
				t.Errorf("offline publishes: got %d want 1 per vacancy", stub.count("test/presence"))
			}
		})
	}
}

func TestProbeUtilLeader_ClaimantDoesNotReportItsOwnVacancy(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.election.presence = "test/presence"
	now := time.Now()
	campaign.attached, campaign.attachedAt, campaign.leading = true, now.Add(-time.Minute), true
	campaign.vacate(now)
	if published := campaign.client.(*leaderStubClient).published("test/presence", metric.AvailabilityOffline); published {
		t.Errorf("offline: got published want none from a host that has just claimed before its lease arrived")
	}
}

func TestProbeUtilLeader_WithdrawalLogsAHostFactAtInfo(t *testing.T) {
	tests := []struct {
		name          string
		eligible      []string
		alive         bool
		expectedLevel slog.Level
		expectedError bool
	}{
		{name: "ineligible_by_config_is_a_host_fact", eligible: []string{"bravo"}, alive: true, expectedLevel: slog.LevelInfo, expectedError: false},
		{name: "stalled_poll_loop_is_a_fault", eligible: []string{"alpha"}, alive: false, expectedLevel: slog.LevelWarn, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			buffer := scribe.EnableBuffer(slog.LevelDebug, 100)
			t.Cleanup(func() { scribe.EnableStdout(slog.LevelDebug) })
			campaign := leaderStubCampaign(testCase.eligible, "alpha")
			campaign.election.alive = func() bool { return testCase.alive }
			campaign.attached, campaign.standing = true, true
			campaign.tick(time.Now())
			found := false
			for _, line := range buffer.Tail(100) {
				if strings.Contains(line.Detail, "candidacy withdrawn") {
					found = true
					if line.Level != testCase.expectedLevel {
						t.Errorf("level: got %v want %v for [%s]", line.Level, testCase.expectedLevel, line.Detail)
					}
				}
			}
			if !found {
				t.Errorf("withdrawal: got no log line want one at %v", testCase.expectedLevel)
			}
		})
	}
}

func TestProbeUtilLeader_GracefulResignationShortensTheSettle(t *testing.T) {
	tests := []struct {
		name              string
		clearCandidacy    bool
		clearLease        bool
		retained          bool
		expectedAfterTick bool
		expectedError     bool
	}{
		{name: "resigned_leader_hands_over_after_one_refresh", clearCandidacy: true, clearLease: true, retained: false, expectedAfterTick: true, expectedError: false},
		{name: "crashed_leader_will_keeps_the_full_settle", clearCandidacy: true, clearLease: false, retained: false, expectedAfterTick: false, expectedError: false},
		{name: "lease_cleared_by_hand_keeps_the_full_settle", clearCandidacy: false, clearLease: true, retained: false, expectedAfterTick: false, expectedError: false},
		{name: "retained_clears_on_attach_keep_the_full_settle", clearCandidacy: true, clearLease: true, retained: true, expectedAfterTick: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "bravo")
			start := time.Now()
			campaign.attached, campaign.standing, campaign.lastAck, campaign.heardSelf = true, true, start.Add(time.Hour), start
			campaign.candidates["alpha"], campaign.candidates["bravo"] = start, start
			alphaLease, _ := json.Marshal(leaderLease{Host: "alpha", Epoch: 1})
			campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: alphaLease})
			if testCase.clearCandidacy {
				campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.candidateTopic("alpha"), retained: testCase.retained})
			}
			if testCase.clearLease {
				campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), retained: testCase.retained})
			}
			if !testCase.clearCandidacy {
				delete(campaign.candidates, "alpha")
			}
			campaign.evaluate(start)
			campaign.evaluate(start.Add(campaign.timing.refresh))
			if leading, _ := campaign.holding(start.Add(campaign.timing.refresh)); leading != testCase.expectedAfterTick {
				t.Errorf("leading after one refresh: got %v want %v", leading, testCase.expectedAfterTick)
			}
			campaign.evaluate(start.Add(campaign.timing.refresh + time.Millisecond))
			campaign.evaluate(start.Add(campaign.timing.settle))
			if leading, _ := campaign.holding(start.Add(campaign.timing.settle)); !leading {
				t.Errorf("leading after the full settle: got false want true, a leader must not re-settle once its own lease arrives")
			}
		})
	}
}

func TestProbeUtilLeader_LeadsWhileConfigsDisagree(t *testing.T) {
	testutil.RequiresDocker(t)
	if _, _, err := testutil.SetupBrokerContainer(t); err != nil {
		t.Fatalf("setup broker container failed: %v", err)
	}
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	content := fmt.Sprintf(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":%q,"port":%q}}}`, os.Getenv("VERNEMQ_HOST"), os.Getenv("VERNEMQ_API_PORT"))
	if err := os.WriteFile(configFile, []byte(content), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	timing := leaderTiming{refresh: 200 * time.Millisecond, publishTimeout: 150 * time.Millisecond, ackWindow: 550 * time.Millisecond,
		keepAlive: 2 * time.Second, pingTimeout: time.Second, ttl: 4 * time.Second, settle: time.Second}
	name := fmt.Sprintf("test-%d", time.Now().UnixNano())
	eligible := map[string][]string{"alpha": {"bravo", "charlie"}, "bravo": {"alpha", "bravo", "charlie"}, "charlie": {"alpha", "bravo", "charlie"}}
	campaigns := map[string]*leaderCampaign{}
	for _, host := range []string{"alpha", "bravo", "charlie"} {
		view := eligible[host]
		campaign, err := newLeaderCampaign(configFile, host, leaderElection{name: name, root: "test/" + name, eligible: func() []string { return view }}, timing)
		if err != nil {
			t.Fatalf("join %s: got %v want nil", host, err)
		}
		ctx, cancel := context.WithCancel(context.Background())
		t.Cleanup(cancel)
		campaigns[host] = campaign
		go campaign.run(ctx)
	}
	deadline := time.Now().Add(timing.settle + 4*time.Second)
	for time.Now().Before(deadline) {
		var holding []string
		for host, campaign := range campaigns {
			if leading, _ := campaign.holding(time.Now()); leading {
				holding = append(holding, host)
			}
		}
		if len(holding) > 1 {
			t.Fatalf("holders: got %v want at most one", holding)
		}
		if len(holding) == 1 {
			if holding[0] != "bravo" {
				t.Fatalf("holder: got %s want bravo, alpha's own config excludes it", holding[0])
			}
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("holder: got none want bravo while alpha's config disagrees with its peers")
}

func TestProbeUtilLeader_TimingInvariants(t *testing.T) {
	for _, scale := range []int{1, 5, 10} {
		t.Run(fmt.Sprintf("scale_%d", scale), func(t *testing.T) {
			timing := leaderTimingOf(scale)
			if timing.ackWindow != 2*timing.refresh+timing.publishTimeout {
				t.Errorf("ackWindow: got %v want two refreshes and a publish timeout [%v]", timing.ackWindow, 2*timing.refresh+timing.publishTimeout)
			}
			if timing.settle <= timing.ackWindow {
				t.Errorf("settle: got %v want above the ackWindow %v, or a deposed holder could overlap its successor", timing.settle, timing.ackWindow)
			}
			if timing.ttl <= timing.ackWindow+timing.refresh {
				t.Errorf("ttl: got %v want above ackWindow plus refresh %v, or a live candidate could read stale", timing.ttl, timing.ackWindow+timing.refresh)
			}
			if timing.keepAlive < time.Second {
				t.Errorf("keepAlive: got %v want at least a second, the MQTT unit", timing.keepAlive)
			}
			if timing.publishTimeout >= timing.refresh {
				t.Errorf("publishTimeout: got %v want below the refresh %v, or renewals queue behind each other", timing.publishTimeout, timing.refresh)
			}
		})
	}
}

func TestProbeUtilLeader_TimingOfScaleOneIsProduction(t *testing.T) {
	expected := leaderTiming{
		refresh: 5 * time.Second, publishTimeout: 3 * time.Second, ackWindow: 13 * time.Second, keepAlive: 10 * time.Second,
		pingTimeout: 5 * time.Second, ttl: 30 * time.Second, settle: 20 * time.Second,
	}
	if actual := leaderTimingOf(1); actual != expected {
		t.Errorf("leaderTimingOf(1): got %+v want %+v", actual, expected)
	}
}

func TestProbeUtilLeader_OneHolderAcrossFailover(t *testing.T) {
	testutil.RequiresDocker(t)
	_, observer, err := testutil.SetupBrokerContainer(t)
	if err != nil {
		t.Fatalf("setup broker container failed: %v", err)
	}
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	content := fmt.Sprintf(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":%q,"port":%q}}}`, os.Getenv("VERNEMQ_HOST"), os.Getenv("VERNEMQ_API_PORT"))
	if err := os.WriteFile(configFile, []byte(content), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	timing := leaderTiming{
		refresh:        200 * time.Millisecond,
		publishTimeout: 150 * time.Millisecond,
		ackWindow:      550 * time.Millisecond,
		keepAlive:      2 * time.Second,
		pingTimeout:    time.Second,
		ttl:            4 * time.Second,
		settle:         time.Second,
	}
	hosts := []string{"alpha", "bravo", "charlie"}
	name := fmt.Sprintf("test-%d", time.Now().UnixNano())
	role := leaderElection{name: name, root: "test/" + name, eligible: func() []string { return hosts }}
	role.presence = "test/" + role.name + "/status"
	var mutex sync.Mutex
	campaigns := map[string]*leaderCampaign{}
	cancels := map[string]context.CancelFunc{}
	join := func(host string) {
		campaign, joinErr := newLeaderCampaign(configFile, host, role, timing)
		if joinErr != nil {
			t.Fatalf("join %s: got %v want nil", host, joinErr)
		}
		ctx, cancel := context.WithCancel(context.Background())
		mutex.Lock()
		campaigns[host], cancels[host] = campaign, cancel
		mutex.Unlock()
		go campaign.run(ctx)
	}
	t.Cleanup(func() {
		mutex.Lock()
		defer mutex.Unlock()
		for _, cancel := range cancels {
			cancel()
		}
	})
	holders := func() []string {
		mutex.Lock()
		defer mutex.Unlock()
		var holding []string
		for host, campaign := range campaigns {
			if leading, _ := campaign.holding(time.Now()); leading {
				holding = append(holding, host)
			}
		}
		return holding
	}
	await := func(phase, want string, within time.Duration) {
		deadline := time.Now().Add(within)
		for time.Now().Before(deadline) {
			holding := holders()
			if len(holding) > 1 {
				t.Fatalf("%s holders: got %v want at most one", phase, holding)
			}
			if len(holding) == 1 && holding[0] == want {
				return
			}
			time.Sleep(20 * time.Millisecond)
		}
		t.Fatalf("%s holder: got %v want [%s] within %v", phase, holders(), want, within)
	}
	hold := func(phase, want string, over time.Duration) {
		deadline := time.Now().Add(over)
		for time.Now().Before(deadline) {
			if holding := holders(); len(holding) != 1 || holding[0] != want {
				t.Fatalf("%s holders: got %v want only [%s] throughout", phase, holding, want)
			}
			time.Sleep(20 * time.Millisecond)
		}
	}
	for _, host := range hosts {
		join(host)
	}
	await("first_election", "alpha", timing.settle+3*time.Second)
	hold("steady", "alpha", 2*time.Second)
	retainedOf := func(topic string) string {
		retained := make(chan string, 1)
		token := observer.Subscribe(topic, 1, func(_ mqtt.Client, message mqtt.Message) {
			select {
			case retained <- string(message.Payload()):
			default:
			}
		})
		if !token.WaitTimeout(2*time.Second) || token.Error() != nil {
			t.Fatalf("subscribe %s: got %v want nil", topic, token.Error())
		}
		defer func() { observer.Unsubscribe(topic).WaitTimeout(2 * time.Second) }()
		select {
		case payload := <-retained:
			return payload
		case <-time.After(2 * time.Second):
			return ""
		}
	}
	lease := retainedOf(role.leaseTopic())
	if presence := retainedOf(role.presence); presence != metric.AvailabilityOnline {
		t.Fatalf("presence: got %q want %q while a holder exists", presence, metric.AvailabilityOnline)
	}
	var claimed leaderLease
	if json.Unmarshal([]byte(lease), &claimed) != nil || claimed.Host != "alpha" || claimed.Epoch == 0 {
		t.Fatalf("lease: got %q want alpha with an epoch", lease)
	}
	mutex.Lock()
	crashed := campaigns["alpha"]
	cancels["alpha"] = func() {}
	delete(campaigns, "alpha")
	mutex.Unlock()
	crashed.session().Disconnect(0)
	await("crash_failover", "bravo", timing.ttl+timing.settle+3*time.Second)
	join("alpha")
	hold("incumbent_survives_a_lower_rejoin", "bravo", timing.ttl+timing.settle)
	mutex.Lock()
	cancelBravo := cancels["bravo"]
	delete(campaigns, "bravo")
	mutex.Unlock()
	cancelBravo()
	await("graceful_handover_without_waiting_out_the_ttl", "alpha", timing.settle+2*time.Second)
	hold("settled_after_handover", "alpha", time.Second)
	if presence := retainedOf(role.presence); presence != metric.AvailabilityOnline {
		t.Fatalf("presence after handover: got %q want %q from the new holder", presence, metric.AvailabilityOnline)
	}
	mutex.Lock()
	for host, cancel := range cancels {
		cancel()
		delete(campaigns, host)
	}
	mutex.Unlock()
	deadline := time.Now().Add(3 * time.Second)
	for retainedOf(role.presence) != metric.AvailabilityOffline && time.Now().Before(deadline) {
		time.Sleep(100 * time.Millisecond)
	}
	if presence := retainedOf(role.presence); presence != metric.AvailabilityOffline {
		t.Fatalf("presence after every holder resigned: got %q want %q", presence, metric.AvailabilityOffline)
	}
}

func TestProbeUtilLeader_YieldsWhenTheBrokerStopsAnswering(t *testing.T) {
	testutil.RequiresDocker(t)
	broker, _, err := testutil.SetupBrokerContainer(t)
	if err != nil {
		t.Fatalf("setup broker container failed: %v", err)
	}
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	content := fmt.Sprintf(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":%q,"port":%q}}}`, os.Getenv("VERNEMQ_HOST"), os.Getenv("VERNEMQ_API_PORT"))
	if err := os.WriteFile(configFile, []byte(content), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	timing := leaderTiming{
		refresh:        200 * time.Millisecond,
		publishTimeout: 150 * time.Millisecond,
		ackWindow:      550 * time.Millisecond,
		keepAlive:      5 * time.Second,
		pingTimeout:    3 * time.Second,
		ttl:            1500 * time.Millisecond,
		settle:         time.Second,
	}
	hosts := []string{"alpha", "bravo"}
	name := fmt.Sprintf("test-%d", time.Now().UnixNano())
	role := leaderElection{name: name, root: "test/" + name, eligible: func() []string { return hosts }}
	campaigns := map[string]*leaderCampaign{}
	for _, host := range hosts {
		campaign, joinErr := newLeaderCampaign(configFile, host, role, timing)
		if joinErr != nil {
			t.Fatalf("join %s: got %v want nil", host, joinErr)
		}
		ctx, cancel := context.WithCancel(context.Background())
		t.Cleanup(cancel)
		campaigns[host] = campaign
		go campaign.run(ctx)
	}
	holders := func() []string {
		var holding []string
		for _, host := range hosts {
			if leading, _ := campaigns[host].holding(time.Now()); leading {
				holding = append(holding, host)
			}
		}
		return holding
	}
	watch := func(phase string, over time.Duration, done func([]string) bool) bool {
		deadline := time.Now().Add(over)
		for time.Now().Before(deadline) {
			holding := holders()
			if len(holding) > 1 {
				t.Fatalf("%s holders: got %v want at most one", phase, holding)
			}
			if done != nil && done(holding) {
				return true
			}
			time.Sleep(10 * time.Millisecond)
		}
		return done == nil
	}
	if !watch("first_election", timing.settle+3*time.Second, func(holding []string) bool { return len(holding) == 1 }) {
		t.Fatalf("first_election holder: got %v want one within the settle", holders())
	}
	containerID := broker.GetContainerID()
	if out, pauseErr := exec.Command("docker", "pause", containerID).CombinedOutput(); pauseErr != nil {
		t.Fatalf("docker pause: got %v %s want nil", pauseErr, out)
	}
	paused := time.Now()
	resumed := false
	t.Cleanup(func() {
		if !resumed {
			_ = exec.Command("docker", "unpause", containerID).Run()
		}
	})
	if !watch("frozen_broker", timing.ackWindow+2*timing.refresh, func(holding []string) bool { return len(holding) == 0 }) {
		t.Fatalf("frozen_broker holders: got %v want none within the ack window of the freeze", holders())
	}
	t.Logf("Yielded [%v] after the broker froze, ack window [%v]", time.Since(paused).Round(time.Millisecond), timing.ackWindow)
	watch("still_frozen", 2*time.Second, func(holding []string) bool { return len(holding) != 0 })
	if holding := holders(); len(holding) != 0 {
		t.Fatalf("still_frozen holders: got %v want none while nothing is acknowledged", holding)
	}
	if out, unpauseErr := exec.Command("docker", "unpause", containerID).CombinedOutput(); unpauseErr != nil {
		t.Fatalf("docker unpause: got %v %s want nil", unpauseErr, out)
	}
	resumed = true
	if !watch("thawed_broker", timing.keepAlive*3+timing.ttl+timing.settle, func(holding []string) bool { return len(holding) == 1 }) {
		t.Fatalf("thawed_broker holder: got %v want one again after the broker answers", holders())
	}
	watch("settled_after_thaw", 2*time.Second, nil)
}

func TestProbeUtilLeader_DeafSessionRedials(t *testing.T) {
	tests := []struct {
		name            string
		echo            bool
		echoRetained    bool
		unacked         bool
		attachedFor     time.Duration
		expectedRedial  bool
		expectedLeading bool
		expectedError   bool
	}{
		{name: "hearing_its_own_renewals_keeps_the_session", echo: true, attachedFor: time.Hour, expectedRedial: false, expectedLeading: true, expectedError: false},
		{name: "acknowledged_but_unheard_past_the_ttl_redials", echo: false, attachedFor: time.Hour, expectedRedial: true, expectedLeading: false, expectedError: false},
		{name: "retained_copies_alone_do_not_prove_delivery", echo: true, echoRetained: true, attachedFor: time.Hour, expectedRedial: true, expectedLeading: false, expectedError: false},
		{name: "unheard_within_the_ttl_of_attaching_waits", echo: false, attachedFor: time.Second, expectedRedial: false, expectedLeading: true, expectedError: false},
		{name: "unacknowledged_renewals_are_left_to_the_ack_window", echo: false, unacked: true, attachedFor: time.Hour, expectedRedial: false, expectedLeading: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			t.Cleanup(config.Reset)
			configFile := filepath.Join(t.TempDir(), "config.json")
			if err := os.WriteFile(configFile, []byte(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":"127.0.0.1","port":"1"}}}`), 0644); err != nil {
				t.Fatalf("write config file failed: %v", err)
			}
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "alpha")
			campaign.configPath = configFile
			stub := campaign.client.(*leaderStubClient)
			stub.retained, stub.unacked = testCase.echoRetained, testCase.unacked
			if !testCase.echo {
				stub.handler = nil
			}
			now := time.Now()
			campaign.attached, campaign.standing, campaign.leading, campaign.epoch = true, true, true, 1
			campaign.attachedAt = now.Add(-testCase.attachedFor)
			campaign.lastAck, campaign.lastLease = now, now
			if testCase.unacked {
				campaign.lastAck, campaign.lastLease = now.Add(-campaign.timing.ackWindow-time.Second), now.Add(-campaign.timing.ackWindow-time.Second)
			}
			campaign.lease, campaign.leaseArrived = leaderLease{Host: "alpha", Epoch: 1}, now
			campaign.candidates["alpha"] = now
			campaign.tick(now)
			t.Cleanup(func() { campaign.session().Disconnect(0) })
			if redialled := campaign.session() != mqtt.Client(stub); redialled != testCase.expectedRedial {
				t.Errorf("redialled: got %v want %v", redialled, testCase.expectedRedial)
			}
			if testCase.expectedRedial && (campaign.retired != mqtt.Client(stub) || !stub.IsConnectionOpen()) {
				t.Errorf("deaf session: got retired [%v] open [%v] want kept open as retired until the fresh session attaches, its will still covering the candidacy", campaign.retired == mqtt.Client(stub), stub.IsConnectionOpen())
			}
			if leading, _ := campaign.holding(time.Now()); leading != testCase.expectedLeading {
				t.Errorf("leading: got %v want %v", leading, testCase.expectedLeading)
			}
		})
	}
}

func TestProbeUtilLeader_StaleAttachDoesNotAdoptAReplacedSession(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	replaced := &leaderStubClient{open: true}
	campaign.attach(replaced)
	if campaign.attached {
		t.Errorf("attached: got true want false for an onConnect from a session the campaign has replaced")
	}
	campaign.attach(campaign.client)
	if !campaign.attached {
		t.Errorf("attached: got false want true for the campaign's current session")
	}
}

func TestProbeUtilLeader_ElectedPeerWithoutALeaseIsFlagged(t *testing.T) {
	tests := []struct {
		name             string
		host             string
		attachedFor      time.Duration
		leaseSeenAgo     time.Duration
		leaseHeld        bool
		bravoOnly        bool
		newlyElected     bool
		expectedOrphaned string
		expectedError    bool
	}{
		{name: "peer_elected_and_unleased_past_a_full_failover", host: "bravo", attachedFor: time.Hour, expectedOrphaned: "alpha", expectedError: false},
		{name: "unleased_within_a_failover_is_a_handover", host: "bravo", attachedFor: 2 * time.Second, expectedOrphaned: "", expectedError: false},
		{name: "a_lease_message_restarts_the_grace", host: "bravo", attachedFor: time.Hour, leaseSeenAgo: 2 * time.Second, expectedOrphaned: "", expectedError: false},
		{name: "a_held_lease_is_not_orphaned", host: "bravo", attachedFor: time.Hour, leaseHeld: true, expectedOrphaned: "", expectedError: false},
		{name: "this_host_elected_is_its_own_claim", host: "alpha", attachedFor: time.Hour, expectedOrphaned: "", expectedError: false},
		{name: "nobody_standing_is_a_vacancy", host: "bravo", attachedFor: time.Hour, bravoOnly: true, expectedOrphaned: "", expectedError: false},
		{name: "a_peer_newly_elected_after_a_long_vacancy_gets_its_settle", host: "bravo", attachedFor: time.Hour, newlyElected: true, expectedOrphaned: "", expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, testCase.host)
			now := time.Now()
			campaign.attached, campaign.attachedAt = true, now.Add(-testCase.attachedFor)
			campaign.electedPeer, campaign.electedAt = "alpha", now.Add(-testCase.attachedFor)
			if testCase.newlyElected {
				campaign.electedPeer = ""
			}
			if testCase.leaseSeenAgo > 0 {
				campaign.leaseSeen = now.Add(-testCase.leaseSeenAgo)
			}
			if testCase.leaseHeld {
				campaign.lease, campaign.leaseArrived, campaign.leaseSeen, campaign.leaseLive = leaderLease{Host: "alpha", Epoch: 1}, now, now, now
			}
			if !testCase.bravoOnly {
				campaign.candidates["alpha"] = now
			}
			campaign.census(now)
			if campaign.orphanedBy != testCase.expectedOrphaned {
				t.Errorf("orphaned: got %q want %q", campaign.orphanedBy, testCase.expectedOrphaned)
			}
		})
	}
}

func TestProbeUtilLeader_OrphanSurvivesAReattachUntilALiveLeaseArrives(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "bravo")
	now := time.Now()
	campaign.attached, campaign.attachedAt, campaign.orphanedBy = true, now, "alpha"
	campaign.candidates["alpha"] = now
	campaign.census(now)
	if campaign.orphanedBy != "alpha" {
		t.Errorf("orphaned: got %q want alpha kept while no lease has arrived since the reattach", campaign.orphanedBy)
	}
	staleLease, _ := json.Marshal(leaderLease{Host: "alpha", Epoch: 1})
	campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: staleLease, retained: true})
	campaign.census(now)
	if campaign.orphanedBy != "alpha" {
		t.Errorf("orphaned: got %q want alpha kept, a retained replay of the stale lease proves nothing is held", campaign.orphanedBy)
	}
	campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: staleLease})
	campaign.census(now)
	if campaign.orphanedBy != "" {
		t.Errorf("orphaned: got %q want cleared once the elected host's lease arrives", campaign.orphanedBy)
	}
}

func TestProbeUtilLeader_RetainedReplayAloneNeverClaims(t *testing.T) {
	tests := []struct {
		name            string
		retainedOnly    bool
		expectedLeading bool
		expectedError   bool
	}{
		{name: "a_live_echo_of_its_own_renewal_lets_it_claim", retainedOnly: false, expectedLeading: true, expectedError: false},
		{name: "a_retained_replay_alone_does_not", retainedOnly: true, expectedLeading: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
			stub := campaign.client.(*leaderStubClient)
			stub.retained = testCase.retainedOnly
			now := time.Now()
			campaign.attached, campaign.standing, campaign.attachedAt, campaign.lastAck = true, true, now.Add(-time.Second), now
			campaign.candidates["alpha"] = now
			campaign.electedFrom = now.Add(-campaign.timing.settle - time.Second)
			campaign.tick(now)
			if leading, _ := campaign.holding(time.Now()); leading != testCase.expectedLeading {
				t.Errorf("leading: got %v want %v", leading, testCase.expectedLeading)
			}
		})
	}
}

func TestProbeUtilLeader_RestandingIsNotMistakenForDeafness(t *testing.T) {
	alive := false
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.configPath = leaderUnreachableConfig(t)
	campaign.election.alive = func() bool { return alive }
	echo := &leaderDelayedEchoClient{leaderStubClient: campaign.client.(*leaderStubClient), delay: 5 * time.Millisecond}
	campaign.client = echo
	start := time.Now()
	campaign.attached, campaign.attachedAt, campaign.standing, campaign.lastAck, campaign.heardSelf = true, start.Add(-time.Hour), true, start, start
	campaign.tick(start)
	echo.waiting.Wait()
	if campaign.standing {
		t.Fatalf("setup standing: got true want withdrawn while unfit")
	}
	campaign.mutex.Lock()
	campaign.heardSelf = time.Now().Add(-campaign.timing.ttl - time.Second)
	campaign.mutex.Unlock()
	alive = true
	campaign.tick(time.Now())
	t.Cleanup(func() { campaign.session().Disconnect(0) })
	echo.waiting.Wait()
	if campaign.session() != mqtt.Client(echo) {
		t.Errorf("session: got redialled want kept, the first renewal after standing again has had no time to echo")
	}
}

func TestProbeUtilLeader_DeafRedialYieldsToResignation(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "alpha")
	campaign.configPath = leaderUnreachableConfig(t)
	stub := campaign.client.(*leaderStubClient)
	stub.handler = nil
	now := time.Now()
	campaign.attached, campaign.standing, campaign.attachedAt, campaign.lastAck = true, true, now.Add(-time.Hour), now
	stub.onPublish = func(string) func() {
		return func() { campaign.stopping.Store(true) }
	}
	campaign.tick(now)
	t.Cleanup(func() { campaign.session().Disconnect(0) })
	if campaign.session() != mqtt.Client(stub) {
		t.Errorf("session: got a fresh one dialled want none once resignation began")
	}
}

func TestProbeUtilLeader_StaleAttachLeavesTheLiveLeaderAlone(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	now := time.Now()
	campaign.attached, campaign.standing, campaign.leading, campaign.epoch = true, true, true, 1
	campaign.attachedAt, campaign.lastAck, campaign.lastLease = now.Add(-time.Minute), now, now
	campaign.lease, campaign.leaseArrived = leaderLease{Host: "alpha", Epoch: 1}, now
	campaign.candidates["alpha"] = now
	campaign.attach(&leaderStubClient{open: true})
	if leading, _ := campaign.holding(time.Now()); !leading {
		t.Errorf("leading: got false want true, an onConnect from a replaced session must not touch the live one")
	}
}

func TestProbeUtilLeader_AttachSpanningALostConnectionIsDiscarded(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	stub := campaign.client.(*leaderStubClient)
	stub.onPublish = func(string) func() {
		return func() { campaign.detach("connection lost mid attach") }
	}
	campaign.attach(stub)
	if campaign.attached {
		t.Errorf("attached: got true want false, the subscriptions belonged to the connection that was lost")
	}
}

func TestProbeUtilLeader_RetiredSessionCoversTheCandidacyUntilTheFreshOneAttaches(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	retired := &leaderStubClient{open: true}
	campaign.retired = retired
	campaign.attach(campaign.client)
	if !campaign.attached || retired.IsConnectionOpen() || campaign.retired != nil {
		t.Errorf("retired: got attached [%v] open [%v] kept [%v] want it disconnected once the fresh session attached", campaign.attached, retired.IsConnectionOpen(), campaign.retired != nil)
	}
}

func TestProbeUtilLeader_ResignationClearsThroughTheRetiredSession(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	fresh := campaign.client.(*leaderStubClient)
	fresh.open = false
	retired := &leaderStubClient{open: true}
	campaign.retired = retired
	campaign.lease = leaderLease{Host: "alpha", Epoch: 1}
	campaign.resign()
	if !retired.published(campaign.election.candidateTopic("alpha"), "") || !retired.published(campaign.election.leaseTopic(), "") {
		t.Errorf("retired publishes: got %v want the candidacy and lease emptied while the fresh session is still connecting", retired.publishes())
	}
	if retired.IsConnectionOpen() {
		t.Errorf("retired: got open want disconnected after resigning")
	}
}

func TestProbeUtilLeader_DeafRedialConnectsTheFreshSession(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen failed: %v", err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	accepted := make(chan struct{}, 1)
	go func() {
		if conn, acceptErr := listener.Accept(); acceptErr == nil {
			accepted <- struct{}{}
			_ = conn.Close()
		}
	}()
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	port := listener.Addr().(*net.TCPAddr).Port
	if err := os.WriteFile(configFile, fmt.Appendf(nil, `{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":"127.0.0.1","port":"%d"}}}`, port), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.configPath = configFile
	campaign.client.(*leaderStubClient).handler = nil
	now := time.Now()
	campaign.attached, campaign.standing, campaign.attachedAt, campaign.lastAck = true, true, now.Add(-time.Hour), now
	campaign.tick(now)
	t.Cleanup(func() { campaign.session().Disconnect(0) })
	select {
	case <-accepted:
	case <-time.After(3 * time.Second):
		t.Errorf("fresh session: got no connection attempt want one to the broker")
	}
}

func TestProbeUtilLeader_ConsecutiveRedialsAreCountedUntilItHearsItself(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.configPath = leaderUnreachableConfig(t)
	t.Cleanup(func() { campaign.session().Disconnect(0) })
	for range 2 {
		now := time.Now()
		campaign.client = &leaderStubClient{open: true}
		campaign.attached, campaign.standing, campaign.attachedAt, campaign.lastAck = true, true, now.Add(-time.Hour), now
		campaign.tick(now)
	}
	if campaign.redials != 2 {
		t.Errorf("redials: got %d want 2", campaign.redials)
	}
	echoing := &leaderStubClient{open: true}
	echoing.handler = campaign.observe
	campaign.client = echoing
	now := time.Now()
	campaign.attached, campaign.attachedAt, campaign.lastAck = true, now.Add(-time.Second), now
	campaign.tick(now)
	if campaign.redials != 0 {
		t.Errorf("redials: got %d want 0 once it hears itself again", campaign.redials)
	}
}

func TestProbeUtilLeader_RetiredSessionDeliveriesAreIgnored(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	retired := &leaderStubClient{open: true}
	campaign.retired = retired
	campaign.observe(retired, leaderStubMessage{topic: campaign.election.candidateTopic("alpha"), payload: []byte(`{"host":"alpha"}`)})
	if !campaign.heardSelf.IsZero() || len(campaign.candidates) != 0 {
		t.Errorf("view: got heard [%v] candidates [%v] want untouched, only the current session proves delivery", campaign.heardSelf, campaign.candidates)
	}
}

func TestProbeUtilLeader_BriefAckFailuresDoNotHideDeafness(t *testing.T) {
	tests := []struct {
		name           string
		ackGap         time.Duration
		expectedRedial bool
		expectedError  bool
	}{
		{name: "a_brief_ack_failure_keeps_the_silence_running", ackGap: time.Second, expectedRedial: true, expectedError: false},
		{name: "acks_lost_past_the_ttl_restart_the_silence", ackGap: time.Minute, expectedRedial: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
			campaign.configPath = leaderUnreachableConfig(t)
			stub := campaign.client.(*leaderStubClient)
			stub.handler = nil
			now := time.Now()
			campaign.attached, campaign.standing, campaign.attachedAt = true, true, now.Add(-time.Hour)
			campaign.lastAck, campaign.renewFailing = now.Add(-testCase.ackGap), true
			campaign.tick(now)
			t.Cleanup(func() { campaign.session().Disconnect(0) })
			if redialled := campaign.session() != mqtt.Client(stub); redialled != testCase.expectedRedial {
				t.Errorf("redialled: got %v want %v", redialled, testCase.expectedRedial)
			}
		})
	}
}

func TestProbeUtilLeader_OrphanFollowsTheElectedPeer(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha", "bravo", "charlie"}, "charlie")
	now := time.Now()
	campaign.attached, campaign.attachedAt, campaign.orphanedBy = true, now.Add(-time.Hour), "alpha"
	campaign.electedPeer, campaign.electedAt = "alpha", now.Add(-time.Hour)
	campaign.candidates["bravo"] = now
	campaign.census(now)
	if campaign.orphanedBy != "" {
		t.Errorf("orphaned: got %q want cleared once alpha is no longer elected", campaign.orphanedBy)
	}
	later := now.Add(campaign.timing.settle + 2*campaign.timing.ttl + time.Second)
	campaign.candidates["bravo"] = later
	campaign.census(later)
	if campaign.orphanedBy != "bravo" {
		t.Errorf("orphaned: got %q want bravo after its own grace", campaign.orphanedBy)
	}
}

func TestProbeUtilLeader_RetainedLeaseIsNeverLive(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "charlie")
	alpha, _ := json.Marshal(leaderLease{Host: "alpha", Epoch: 1})
	bravo, _ := json.Marshal(leaderLease{Host: "bravo", Epoch: 2})
	campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: alpha})
	campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: bravo, retained: true})
	if !campaign.leaseLive.IsZero() {
		t.Errorf("live lease: got [%v] want none, bravo's lease arrived only as a retained replay", campaign.leaseLive)
	}
}

func TestProbeUtilLeader_RetainedLeaseAgesFromItsLastWrite(t *testing.T) {
	tests := []struct {
		name           string
		leaseHost      string
		lastWriteAgo   time.Duration
		expectedLeader string
		expectedError  bool
	}{
		{name: "own_lease_written_within_the_ttl_keeps_incumbency", leaseHost: "max", lastWriteAgo: time.Second, expectedLeader: "max", expectedError: false},
		{name: "own_lease_written_past_the_ttl_reads_stale_as_peers_see_it", leaseHost: "max", lastWriteAgo: 5 * time.Second, expectedLeader: "mad", expectedError: false},
		{name: "own_lease_never_written_by_this_process_is_stale", leaseHost: "max", lastWriteAgo: 0, expectedLeader: "mad", expectedError: false},
		{name: "peer_lease_replayed_on_attach_counts_from_arrival", leaseHost: "meg", lastWriteAgo: 0, expectedLeader: "meg", expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"mad", "max", "meg"}, "max")
			now := time.Now()
			if testCase.lastWriteAgo > 0 {
				campaign.lastLease = now.Add(-testCase.lastWriteAgo)
			}
			campaign.candidates["mad"], campaign.candidates["max"], campaign.candidates["meg"] = now, now, now
			payload, _ := json.Marshal(leaderLease{Host: testCase.leaseHost, Epoch: 1})
			campaign.observe(campaign.client, leaderStubMessage{topic: campaign.election.leaseTopic(), payload: payload, retained: true})
			if leader := leaderElected(campaign.election.eligible(), campaign.candidates, campaign.lease, campaign.leaseArrived, time.Now(), campaign.timing.ttl); leader != testCase.expectedLeader {
				t.Errorf("leader: got %q want %q", leader, testCase.expectedLeader)
			}
		})
	}
}

type leaderStubPublish struct {
	topic   string
	payload string
}

type leaderStubClient struct {
	mutex     sync.Mutex
	open      bool
	sent      []leaderStubPublish
	onPublish func(topic string) func()
	handler   mqtt.MessageHandler
	retained  bool
	unacked   bool
}

type leaderStubToken struct {
	hook   func()
	failed bool
}

type leaderStubMessage struct {
	topic    string
	payload  []byte
	retained bool
}

func TestProbeUtilLeader_HoldsOnlyWhileTheLeaseNamesIt(t *testing.T) {
	tests := []struct {
		name            string
		leaseHost       string
		expectedLeading bool
		expectedError   bool
	}{
		{name: "lease_names_this_host", leaseHost: "alpha", expectedLeading: true, expectedError: false},
		{name: "lease_overwritten_by_a_concurrent_claimant", leaseHost: "bravo", expectedLeading: false, expectedError: false},
		{name: "no_lease_received_yet", leaseHost: "", expectedLeading: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			campaign := leaderStubCampaign([]string{"alpha", "bravo"}, "alpha")
			now := time.Now()
			campaign.attached, campaign.standing, campaign.leading = true, true, true
			campaign.lastAck, campaign.lastLease, campaign.epoch = now, now, 1
			campaign.lease, campaign.leaseArrived = leaderLease{Host: testCase.leaseHost, Epoch: 1}, now
			if leading, _ := campaign.holding(now); leading != testCase.expectedLeading {
				t.Errorf("leading: got %v want %v", leading, testCase.expectedLeading)
			}
		})
	}
}

func TestProbeUtilLeader_ResignationMidTickPublishesNothingAfter(t *testing.T) {
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	now := time.Now()
	campaign.attached, campaign.standing = true, true
	campaign.candidates["alpha"] = now
	campaign.electedFrom = now.Add(-campaign.timing.settle - time.Second)
	stub := campaign.client.(*leaderStubClient)
	stub.onPublish = func(topic string) func() {
		if topic != campaign.election.candidateTopic("alpha") {
			return nil
		}
		return func() { campaign.stopping.Store(true) }
	}
	campaign.tick(now)
	if count := stub.count(campaign.election.leaseTopic()); count != 0 {
		t.Errorf("lease publishes: got %d want 0 once resignation began inside the tick", count)
	}
	if leading, _ := campaign.holding(time.Now()); leading {
		t.Errorf("leading: got true want false while stopping")
	}
}

func TestProbeUtilLeader_PresenceRequiresHoldingTheRole(t *testing.T) {
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(configFile, []byte(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":"127.0.0.1","port":"1"}}}`), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	campaign := leaderStubCampaign([]string{"alpha"}, "alpha")
	campaign.configPath = configFile
	campaign.election.presence = "test/presence"
	campaign.appear()
	t.Cleanup(func() { campaign.vanish("test cleanup") })
	campaign.presenceMu.Lock()
	present := campaign.present
	campaign.presenceMu.Unlock()
	if present != nil {
		t.Errorf("presence: got a session opened want none for a host that does not hold the role")
	}
}

func leaderStubCampaign(eligible []string, host string) *leaderCampaign {
	campaign := newLeaderCampaignState("", host, leaderElection{name: "test", root: "test/election", eligible: func() []string { return eligible }}, leaderTiming{
		refresh: 200 * time.Millisecond, publishTimeout: 150 * time.Millisecond, ackWindow: 550 * time.Millisecond,
		keepAlive: 2 * time.Second, pingTimeout: time.Second, ttl: 4 * time.Second, settle: time.Second,
	})
	campaign.client = &leaderStubClient{open: true, handler: campaign.observe}
	return campaign
}

func (s *leaderStubClient) IsConnected() bool      { return s.open }
func (s *leaderStubClient) IsConnectionOpen() bool { return s.open }
func (s *leaderStubClient) Connect() mqtt.Token    { return &leaderStubToken{} }
func (s *leaderStubClient) Disconnect(uint)        { s.open = false }

func (s *leaderStubClient) Publish(topic string, _ byte, _ bool, payload any) mqtt.Token {
	body := ""
	switch typed := payload.(type) {
	case []byte:
		body = string(typed)
	case string:
		body = typed
	}
	s.mutex.Lock()
	s.sent = append(s.sent, leaderStubPublish{topic: topic, payload: body})
	handler, retained, unacked := s.handler, s.retained, s.unacked
	s.mutex.Unlock()
	if handler != nil {
		handler(s, leaderStubMessage{topic: topic, payload: []byte(body), retained: retained})
	}
	token := &leaderStubToken{failed: unacked}
	if s.onPublish != nil {
		token.hook = s.onPublish(topic)
	}
	return token
}

func (s *leaderStubClient) Subscribe(string, byte, mqtt.MessageHandler) mqtt.Token {
	return &leaderStubToken{}
}

func (s *leaderStubClient) SubscribeMultiple(map[string]byte, mqtt.MessageHandler) mqtt.Token {
	return &leaderStubToken{}
}

func (s *leaderStubClient) Unsubscribe(...string) mqtt.Token     { return &leaderStubToken{} }
func (s *leaderStubClient) AddRoute(string, mqtt.MessageHandler) {}
func (s *leaderStubClient) DeleteRoute(string)                   {}

func (s *leaderStubClient) OptionsReader() mqtt.ClientOptionsReader {
	return mqtt.ClientOptionsReader{}
}

func (s *leaderStubClient) publishes() []leaderStubPublish {
	s.mutex.Lock()
	defer s.mutex.Unlock()
	return append([]leaderStubPublish(nil), s.sent...)
}

func (s *leaderStubClient) published(topic, payload string) bool {
	for _, sent := range s.publishes() {
		if sent.topic == topic && sent.payload == payload {
			return true
		}
	}
	return false
}

func (s *leaderStubClient) count(topic string) int {
	count := 0
	for _, sent := range s.publishes() {
		if sent.topic == topic {
			count++
		}
	}
	return count
}

func (t *leaderStubToken) Wait() bool { return t.WaitTimeout(0) }

func (t *leaderStubToken) WaitTimeout(time.Duration) bool {
	if t.hook != nil {
		t.hook()
	}
	return !t.failed
}

func (t *leaderStubToken) Done() <-chan struct{} {
	done := make(chan struct{})
	close(done)
	return done
}

func (t *leaderStubToken) Error() error       { return nil }
func (m leaderStubMessage) Duplicate() bool   { return false }
func (m leaderStubMessage) Qos() byte         { return 1 }
func (m leaderStubMessage) Retained() bool    { return m.retained }
func (m leaderStubMessage) Topic() string     { return m.topic }
func (m leaderStubMessage) MessageID() uint16 { return 0 }
func (m leaderStubMessage) Payload() []byte   { return m.payload }
func (m leaderStubMessage) Ack()              {}

type leaderDelayedEchoClient struct {
	*leaderStubClient
	delay   time.Duration
	waiting sync.WaitGroup
}

func (d *leaderDelayedEchoClient) Publish(topic string, qos byte, retained bool, payload any) mqtt.Token {
	d.leaderStubClient.mutex.Lock()
	handler := d.handler
	d.handler = nil
	d.leaderStubClient.mutex.Unlock()
	token := d.leaderStubClient.Publish(topic, qos, retained, payload)
	d.leaderStubClient.mutex.Lock()
	d.handler = handler
	d.leaderStubClient.mutex.Unlock()
	body, _ := payload.([]byte)
	if handler != nil {
		d.waiting.Go(func() {
			time.Sleep(d.delay)
			handler(d, leaderStubMessage{topic: topic, payload: body})
		})
	}
	return token
}

func leaderUnreachableConfig(t *testing.T) string {
	t.Cleanup(config.Reset)
	configFile := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(configFile, []byte(`{"asystem":{"version":"10.100.6000","host":"alpha","broker":{"host":"127.0.0.1","port":"1"}}}`), 0644); err != nil {
		t.Fatalf("write config file failed: %v", err)
	}
	return configFile
}

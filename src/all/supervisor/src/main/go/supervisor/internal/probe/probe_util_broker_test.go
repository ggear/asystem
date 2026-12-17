package probe

import (
	"errors"
	"slices"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

type stubToken struct {
	granted bool
	done    chan struct{}
}

type stubClient struct {
	connected  bool
	granted    bool
	subscribes atomic.Int64
	mutex      sync.Mutex
	handlers   map[string]mqtt.MessageHandler
}

type stubMessage struct {
	topic   string
	payload string
}

func TestProbeUtilBroker_PayloadsKeepLatestPerTopic(t *testing.T) {
	store := &brokerPayloads{payloads: map[string]string{}}
	store.collect(nil, stubMessage{topic: "tasmota/stat/POWER", payload: "OFF"})
	store.collect(nil, stubMessage{topic: "tasmota/stat/POWER", payload: "ON"})
	store.collect(nil, stubMessage{topic: "supervisor/leader/backup/election", payload: "{}"})
	snapshot := store.snapshot()
	if got := snapshot["tasmota/stat/POWER"]; got != "ON" {
		t.Errorf("latest payload: got %q want %q", got, "ON")
	}
	if len(snapshot) != 2 {
		t.Errorf("topics: got %d want %d", len(snapshot), 2)
	}
	snapshot["tasmota/stat/POWER"] = "mutated"
	if again := store.snapshot(); again["tasmota/stat/POWER"] != "ON" {
		t.Errorf("snapshot aliases the store: got %q want %q", again["tasmota/stat/POWER"], "ON")
	}
}

func TestProbeUtilBroker_WatcherReportsFreshOnlyWhenConnectedAndReady(t *testing.T) {
	tests := []struct {
		name          string
		connected     bool
		ready         bool
		wantFresh     bool
		wantResubcrib bool
		expectedError bool
	}{
		{"connected and subscribed is fresh", true, true, true, false, false},
		{"connected but never granted is unknown", true, false, false, true, false},
		{"disconnected is unknown", false, false, false, false, false},
		{"disconnected while still marked ready is unknown", false, true, false, false, false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			client := &stubClient{connected: testCase.connected}
			watch := &brokerWatcher{
				brokerPayloads: brokerPayloads{payloads: map[string]string{"a/b": "1"}},
				client:         client,
				filters:        []string{"a/b"},
				ready:          testCase.ready,
			}
			retained, fresh := watch.readRetained()
			if fresh != testCase.wantFresh {
				t.Errorf("fresh: got %v want %v", fresh, testCase.wantFresh)
			}
			if retained["a/b"] != "1" {
				t.Errorf("payload: got %q want %q", retained["a/b"], "1")
			}
			if testCase.wantResubcrib {
				deadline := time.Now().Add(2 * time.Second)
				for client.subscribes.Load() == 0 && time.Now().Before(deadline) {
					time.Sleep(5 * time.Millisecond)
				}
				if client.subscribes.Load() == 0 {
					t.Error("resubscribe: got none want one, a connected but ungranted watcher must retry")
				}
			}
		})
	}
}

func TestProbeUtilBroker_WatcherIsDeafWithoutItsHeartbeat(t *testing.T) {
	tests := []struct {
		name          string
		heartbeat     string
		ready         bool
		readyAgo      time.Duration
		heardAgo      time.Duration
		expectedDeaf  bool
		expectedError bool
	}{
		{name: "no_heartbeat_declared_is_never_deaf", heartbeat: "", ready: true, readyAgo: time.Hour, expectedDeaf: false, expectedError: false},
		{name: "not_yet_attached_is_left_to_readiness", heartbeat: "a/heartbeat", ready: false, readyAgo: time.Hour, expectedDeaf: false, expectedError: false},
		{name: "heard_within_the_window", heartbeat: "a/heartbeat", ready: true, readyAgo: time.Hour, heardAgo: time.Second, expectedDeaf: false, expectedError: false},
		{name: "silent_since_attaching_past_the_window", heartbeat: "a/heartbeat", ready: true, readyAgo: time.Hour, expectedDeaf: true, expectedError: false},
		{name: "heard_only_before_the_current_attach", heartbeat: "a/heartbeat", ready: true, readyAgo: time.Hour, heardAgo: 2 * time.Hour, expectedDeaf: true, expectedError: false},
		{name: "attached_within_the_window", heartbeat: "a/heartbeat", ready: true, readyAgo: time.Second, expectedDeaf: false, expectedError: false},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			now := time.Now()
			watch := &brokerWatcher{brokerPayloads: brokerPayloads{payloads: map[string]string{}}, client: &stubClient{connected: true}, heartbeat: testCase.heartbeat, ready: testCase.ready, readyAt: now.Add(-testCase.readyAgo)}
			if testCase.heardAgo > 0 {
				watch.heardAt = now.Add(-testCase.heardAgo)
			}
			if _, deaf := watch.deaf(time.Minute); deaf != testCase.expectedDeaf {
				t.Errorf("deaf: got %v want %v", deaf, testCase.expectedDeaf)
			}
		})
	}
}

func TestProbeUtilBroker_HeartbeatCountsOnlyLiveDeliveries(t *testing.T) {
	client := &stubClient{connected: true, granted: true}
	watch := &brokerWatcher{brokerPayloads: brokerPayloads{payloads: map[string]string{}}, client: client, filters: []string{"a/watched"}, heartbeat: "a/heartbeat"}
	watch.attach(client)
	client.mutex.Lock()
	heard := client.handlers["a/heartbeat"]
	client.mutex.Unlock()
	if heard == nil {
		t.Fatalf("heartbeat: got no subscription want one on [a/heartbeat]")
	}
	time.Sleep(20 * time.Millisecond)
	heard(client, leaderStubMessage{topic: "a/heartbeat", retained: true})
	if _, deaf := watch.deaf(10 * time.Millisecond); !deaf {
		t.Errorf("deaf: got false want true, a retained copy is replayed by the store and proves no live routing")
	}
	heard(client, leaderStubMessage{topic: "a/heartbeat"})
	if _, deaf := watch.deaf(10 * time.Millisecond); deaf {
		t.Errorf("deaf: got true want false after a live delivery")
	}
	if _, found := watch.snapshot()["a/heartbeat"]; found {
		t.Errorf("payloads: got the heartbeat want it kept out of the watched topics")
	}
}

func TestProbeUtilBroker_AttachInterruptedByALostConnectionIsNotReady(t *testing.T) {
	client := &stubClient{connected: true, granted: true}
	watch := &brokerWatcher{brokerPayloads: brokerPayloads{payloads: map[string]string{}}, client: client, filters: []string{"a/watched"}}
	attached := make(chan struct{})
	go func() {
		watch.attach(client)
		close(attached)
	}()
	deadline := time.Now().Add(time.Second)
	for client.subscribes.Load() == 0 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	watch.forget()
	<-attached
	if _, fresh := watch.readRetained(); fresh {
		t.Errorf("fresh: got true want false, the connection was lost while the attach settled so its subscriptions are gone")
	}
}

func TestProbeUtilBroker_ForgetClearsPayloadsAndReadiness(t *testing.T) {
	watch := &brokerWatcher{
		brokerPayloads: brokerPayloads{payloads: map[string]string{"a/b": "1"}},
		client:         &stubClient{connected: true},
		ready:          true,
	}
	if _, fresh := watch.readRetained(); !fresh {
		t.Fatal("fresh: got false want true before forget")
	}
	watch.forget()
	retained, fresh := watch.readRetained()
	if fresh {
		t.Error("fresh: got true want false after forget")
	}
	if len(retained) != 0 {
		t.Errorf("payloads: got %d want 0, a lost connection must not leave a phantom reading", len(retained))
	}
}

type failingToken struct {
	acknowledged bool
	err          error
}

func TestProbeUtilBroker_SubscribeRefused(t *testing.T) {
	filters := map[string]byte{"b/topic": 1, "a/topic": 1}
	tests := []struct {
		name            string
		token           mqtt.Token
		expectedRefused []string
	}{
		{"an unacknowledged subscribe refuses every filter in order", failingToken{acknowledged: false}, []string{"a/topic", "b/topic"}},
		{"a failed subscribe refuses every filter in order", failingToken{acknowledged: true, err: errors.New("boom")}, []string{"a/topic", "b/topic"}},
		{"an acknowledged subscribe of an unknown token type refuses nothing", failingToken{acknowledged: true}, nil},
	}
	for _, testCase := range tests {
		t.Run(testCase.name, func(t *testing.T) {
			refused, reason := SubscribeRefused(testCase.token, filters, time.Second)
			if !slices.Equal(refused, testCase.expectedRefused) || (len(refused) > 0) != (reason != "") {
				t.Errorf("refused: got %v reason [%s] want %v", refused, reason, testCase.expectedRefused)
			}
		})
	}
}

func (t *stubToken) Wait() bool                     { return t.granted }
func (t *stubToken) WaitTimeout(time.Duration) bool { return t.granted }
func (t *stubToken) Done() <-chan struct{}          { return t.done }
func (t *stubToken) Error() error                   { return nil }
func (c *stubClient) IsConnected() bool             { return c.connected }
func (c *stubClient) IsConnectionOpen() bool        { return c.connected }
func (c *stubClient) Connect() mqtt.Token           { return &stubToken{granted: true, done: closedChannel()} }
func (c *stubClient) Disconnect(uint)               {}

func (c *stubClient) Publish(string, byte, bool, any) mqtt.Token {
	return &stubToken{granted: true, done: closedChannel()}
}

func (c *stubClient) Subscribe(filter string, _ byte, handler mqtt.MessageHandler) mqtt.Token {
	c.subscribes.Add(1)
	c.mutex.Lock()
	if c.handlers == nil {
		c.handlers = map[string]mqtt.MessageHandler{}
	}
	c.handlers[filter] = handler
	c.mutex.Unlock()
	return &stubToken{granted: c.granted, done: closedChannel()}
}

func (c *stubClient) SubscribeMultiple(map[string]byte, mqtt.MessageHandler) mqtt.Token {
	return &stubToken{done: closedChannel()}
}

func (c *stubClient) Unsubscribe(...string) mqtt.Token {
	return &stubToken{granted: true, done: closedChannel()}
}

func (c *stubClient) AddRoute(string, mqtt.MessageHandler)    {}
func (c *stubClient) DeleteRoute(string)                      {}
func (c *stubClient) OptionsReader() mqtt.ClientOptionsReader { return mqtt.ClientOptionsReader{} }

func closedChannel() chan struct{} {
	done := make(chan struct{})
	close(done)
	return done
}

func (m stubMessage) Duplicate() bool                 { return false }
func (m stubMessage) Qos() byte                       { return 1 }
func (m stubMessage) Retained() bool                  { return true }
func (m stubMessage) Topic() string                   { return m.topic }
func (m stubMessage) MessageID() uint16               { return 0 }
func (m stubMessage) Payload() []byte                 { return []byte(m.payload) }
func (m stubMessage) Ack()                            {}
func (t failingToken) Wait() bool                     { return t.acknowledged }
func (t failingToken) WaitTimeout(time.Duration) bool { return t.acknowledged }
func (t failingToken) Done() <-chan struct{}          { return nil }
func (t failingToken) Error() error                   { return t.err }

func brokerWatcherWith(client mqtt.Client, payloads map[string]string) *brokerWatcher {
	return &brokerWatcher{brokerPayloads: brokerPayloads{payloads: payloads}, client: client}
}

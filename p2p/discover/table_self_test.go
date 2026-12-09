package discover

// Regression tests for the zombie-networking defect of go-zenon#360: the
// local node's own record could be bonded into the routing table (remotes
// return it in answer to the routine refresh Lookup(self.ID), and the
// ping succeeds on a NAT with hairpin). After total peer loss the table
// then held only self: Lookup never queried self (asked[self]) so it was
// never evicted, closest() returned a non-empty [self], and the
// empty-table reseed never ran — zero discovery packets until restart.
// The counting transport below stands in for the UDP transport.
//
// This 0.0.10.x backport variant drives the table with single-digit packet
// counts and no healthy era: the v0.0.10 pingpong monitor can leak bonding
// slots (fixed on dev), so a long lookup loop like the dev version of this
// test would deadlock on this base for reasons unrelated to the fix. One
// bootstrap, one direct bond and one lookup stay far below the slot budget
// and still discriminate: without the fix the lookup emits zero packets,
// with the fix it reseeds and pings the nursery.

import (
	"crypto/rand"
	"net"
	"sync"
	"sync/atomic"
	"testing"
)

// selfReturningTransport answers findnode with the nodes the remote knows,
// which includes the local node itself. Every packet the table would send
// is counted; remotes can be killed at once (mass peer loss).
type selfReturningTransport struct {
	self     NodeID
	selfAddr *net.UDPAddr
	remotes  []*Node
	dead     atomic.Bool
	pings    atomic.Int64
	finds    atomic.Int64
}

func (tr *selfReturningTransport) ping(id NodeID, _ *net.UDPAddr) error {
	tr.pings.Add(1)
	if id == tr.self {
		return nil // NAT hairpin: our own ping reaches our own socket
	}
	if tr.dead.Load() {
		return errTimeout
	}
	return nil
}
func (tr *selfReturningTransport) waitping(NodeID) error { return errTimeout }
func (tr *selfReturningTransport) findnode(to NodeID, _ *net.UDPAddr, _ NodeID) ([]*Node, error) {
	tr.finds.Add(1)
	if tr.dead.Load() {
		return nil, errTimeout
	}
	// Healthy remotes answer with the nodes they know - which includes us.
	out := []*Node{newNode(tr.self, tr.selfAddr.IP, uint16(tr.selfAddr.Port), uint16(tr.selfAddr.Port))}
	for _, r := range tr.remotes {
		if r.ID != to {
			out = append(out, newNode(r.ID, r.IP, r.UDP, r.TCP))
		}
	}
	return out, nil
}
func (tr *selfReturningTransport) close() {}

func randTestID() (id NodeID) { rand.Read(id[:]); return }

// selfTable returns a table over the counting transport whose remotes are
// already dead, with self freshly bonded the way a hairpin NAT would let it
// happen. Without the fix self lands in bucket 0; with the fix the bond is
// refused and the table stays empty.
func selfTable(t *testing.T) (*Table, *selfReturningTransport) {
	t.Helper()
	self := randTestID()
	selfAddr := &net.UDPAddr{IP: net.IP{87, 144, 40, 227}, Port: 38995}
	tr := &selfReturningTransport{self: self, selfAddr: selfAddr}
	var nursery []*Node
	for i := 0; i < 4; i++ {
		n := newNode(randTestID(), net.IP{10, 0, 0, byte(i + 1)}, 35995, 35995)
		tr.remotes = append(tr.remotes, n)
		nursery = append(nursery, n)
	}
	tr.dead.Store(true) // total peer loss from the start
	tab := newTable(tr, self, selfAddr, "")
	tab.Bootstrap(nursery)
	// The routine refresh Lookup(self.ID) makes remotes hand us our own
	// record; bonding it is what the fix refuses.
	tab.bond(false, self, selfAddr, 35995)
	return tab, tr
}

func (tab *Table) hasSelfEntry() bool {
	tab.mutex.Lock()
	defer tab.mutex.Unlock()
	for _, b := range tab.buckets {
		for _, n := range b.entries {
			if n.ID == tab.self.ID {
				return true
			}
		}
	}
	return false
}

// Bonding our own record must not put self into a bucket: self can never be
// queried (Lookup marks it asked) or dialed (rejected as self), so it only
// ever makes a bucket look non-empty and blocks the reseed path once every
// real peer is gone. Fails if any bucket holds self.
func TestBondWithOwnRecordDoesNotInsertSelf(t *testing.T) {
	tab, _ := selfTable(t)
	defer tab.Close()
	if tab.hasSelfEntry() {
		t.Fatal("the local node's own record was inserted into the routing table")
	}
}

// With self refused, the table is empty after total peer loss, so a lookup
// must run the empty-table reseed and ping the nursery instead of returning
// the inert self record: a node that silently stops discovering stays
// network-silent for as long as its loops keep cycling. Fails if the lookup
// emits no packets — the exact zero-UDP signature of the incident.
func TestTableReseedsAfterTotalPeerLoss(t *testing.T) {
	tab, tr := selfTable(t)
	defer tab.Close()

	before := tr.pings.Load() + tr.finds.Load()
	result := tab.Lookup(randTestID(), new(sync.WaitGroup), false)
	packets := tr.pings.Load() + tr.finds.Load() - before
	if packets == 0 {
		t.Fatalf("lookup emitted no packets after total peer loss (result=%d entries)", len(result))
	}
}

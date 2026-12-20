package mcprelay

import (
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"sync"
	"time"

	sr "github.com/anencore94/streamredact/bindings/go"
)

const sessionHeader = "Mcp-Session-Id"

type session struct {
	upstream string
	expires  time.Time
	busy     bool
}

type sessions struct {
	mu      sync.Mutex
	live    map[string]*session
	pending int
	limit   int
	ttl     time.Duration
}

// NewSessionHandler requires a new session on initialize and a valid alias on
// all other requests. Deploy per trust domain behind authentication. The caller
// controls the fixed lifetime and maximum number of local aliases.
func NewSessionHandler(engine *sr.Engine, target string, paths []string, limit int, ttl time.Duration) (http.Handler, error) {
	if limit < 1 || ttl <= 0 {
		return nil, sr.ErrInvalid
	}
	h, err := New(engine, target, paths)
	if err != nil {
		return nil, err
	}
	h.(*relay).sessions = &sessions{live: make(map[string]*session), limit: limit, ttl: ttl}
	return h, nil
}

// A lease serializes dispatch and deletion within one session. Different
// sessions run independently. Pending initializations count towards capacity.
type lease struct {
	store   *sessions
	alias   string
	current *session
	remove  bool
}

func (s *sessions) begin(headers http.Header, init bool) (*lease, int) {
	ids := headers.Values(sessionHeader)
	l := &lease{store: s}
	if s == nil {
		if len(ids) != 0 {
			return nil, 400
		}
		return l, 0
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	now := time.Now()
	if init {
		if len(ids) != 0 {
			return nil, 400
		}
		for k, v := range s.live {
			if !v.busy && !now.Before(v.expires) {
				delete(s.live, k)
			}
		}
		if len(s.live)+s.pending >= s.limit {
			return nil, 503
		}
		s.pending++
		return l, 0
	}
	if len(ids) != 1 || len(ids[0]) != 64 {
		return nil, 400
	}
	l.alias = ids[0]
	l.current = s.live[l.alias]
	if l.current == nil {
		return nil, 404
	}
	if l.current.busy {
		return nil, 409
	}
	if !now.Before(l.current.expires) {
		delete(s.live, l.alias)
		return nil, 404
	}
	l.current.busy = true
	return l, 0
}

func (l *lease) finish() {
	s := l.store
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if l.current == nil {
		s.pending--
		return
	}
	if l.remove {
		delete(s.live, l.alias)
	} else {
		l.current.busy = false
	}
}

func (l *lease) accept(h http.Header) bool {
	ids := h.Values(sessionHeader)
	if l.store == nil {
		return len(ids) == 0
	}
	if l.current != nil {
		return len(ids) == 0 || (len(ids) == 1 && ids[0] == l.current.upstream)
	}
	if len(ids) != 1 || len(ids[0]) == 0 || len(ids[0]) > 256 {
		return false
	}
	for _, c := range ids[0] {
		if c < 0x21 || c > 0x7e {
			return false
		}
	}
	return true
}

// Only mint an alias after the complete initialize result has passed policy.
func (l *lease) publish(w http.ResponseWriter, upstream string) bool {
	s := l.store
	if s == nil || l.current != nil {
		return true
	}
	var token [32]byte
	rand.Read(token[:])
	alias := hex.EncodeToString(token[:])
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.live[alias] != nil {
		return false
	}
	for _, v := range s.live {
		if v.upstream == upstream {
			return false
		}
	}
	s.pending--
	l.current = &session{upstream: upstream, expires: time.Now().Add(s.ttl), busy: true}
	l.alias = alias
	s.live[alias] = l.current
	w.Header().Set(sessionHeader, alias)
	return true
}

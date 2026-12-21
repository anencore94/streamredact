// Command streamredact-mcp runs a loopback-only MCP relay.
package main

import (
	"context"
	"flag"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	sr "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/mcprelay"
)

func local(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != "127.0.0.1:8787" && r.Host != "localhost:8787" {
			w.WriteHeader(403)
			return
		}
		next.ServeHTTP(w, r)
	})
}

func main() {
	sessions := flag.Bool("sessions", false, "require session aliases for a stateful upstream")
	target := flag.String("upstream", "", "fixed MCP endpoint")
	file := flag.String("policy", "", "path to JSON policy")
	paths := flag.String("paths", "$.result.content[*].text", "comma-separated result paths")
	flag.Parse()
	policy, err := os.ReadFile(*file)
	if err != nil {
		log.Fatal("cannot read policy")
	}
	engine, err := sr.NewNative(context.Background(), policy, 4)
	if err != nil {
		log.Fatal("cannot initialize native policy")
	}
	defer engine.Close()
	var h http.Handler
	if *sessions {
		h, err = mcprelay.NewSessionHandler(engine, *target, strings.Split(*paths, ","), 128, 30*time.Minute)
	} else {
		h, err = mcprelay.New(engine, *target, strings.Split(*paths, ","))
	}
	if err != nil {
		log.Fatal("invalid relay configuration")
	}
	server := http.Server{Addr: "127.0.0.1:8787", Handler: local(h), ReadTimeout: 15 * time.Second, WriteTimeout: 50 * time.Second, IdleTimeout: 30 * time.Second}
	log.Fatal(server.ListenAndServe())
}

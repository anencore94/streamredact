package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestHost(t *testing.T) {
	for host, status := range map[string]int{"localhost:8787": 204, "127.0.0.1:8787": 204, "outside.example": 403} {
		w := httptest.NewRecorder()
		local(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(204) })).ServeHTTP(w, httptest.NewRequest("POST", "http://"+host+"/mcp", nil))
		if w.Code != status {
			t.Fatal(host, w.Code)
		}
	}
}

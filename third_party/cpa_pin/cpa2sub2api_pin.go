package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/gin-gonic/gin"
	"__CPA_MODULE__/sdk/api/handlers"
	coreauth "__CPA_MODULE__/sdk/cliproxy/auth"
)

const cpaPinHeader = "X-CPA2Sub2API-Pin"
const cpaPinRegistry = "/__cpa2sub2api/registry"

var cpaPinHex = regexp.MustCompile("^[a-f0-9]+$")

type cpaPinClaim struct {
	Version          int    `json:"v"`
	Generation       string `json:"generation"`
	SourceSHA256     string `json:"source_sha256"`
	RouteID          string `json:"route_id"`
	AuthID           string `json:"auth_id"`
	CredentialSHA256 string `json:"credential_sha256"`
	HeadersSHA256    string `json:"headers_sha256"`
	IssuedAt         int64  `json:"ts"`
	Nonce            string `json:"nonce"`
	Method           string `json:"method"`
	RequestURI       string `json:"request_uri"`
}

type cpaPinEntry struct {
	Section          string `json:"section"`
	BaseURL          string `json:"base_url"`
	CredentialSHA256 string `json:"credential_sha256"`
	HeadersSHA256    string `json:"headers_sha256"`
	AuthID           string `json:"auth_id"`
}

func cpaPinIsHex(value string, length int) bool {
	return len(value) == length && cpaPinHex.MatchString(value)
}

func cpaPinAuthEntry(auth *coreauth.Auth) (cpaPinEntry, []string, bool) {
	if auth == nil || auth.Disabled || auth.ID == "" || !strings.HasPrefix(auth.Attributes["source"], "config:") {
		return cpaPinEntry{}, nil, false
	}
	section := ""
	if auth.Attributes["compat_name"] != "" {
		section = "openai-compatibility"
	} else {
		switch auth.Provider {
		case "codex", "claude", "gemini", "xai":
			section = auth.Provider + "-api-key"
		}
	}
	key, base := auth.Attributes["api_key"], auth.Attributes["base_url"]
	if section == "" || key == "" || base == "" {
		return cpaPinEntry{}, nil, false
	}
	headers := map[string]string{}
	names := make([]string, 0)
	for attribute, value := range auth.Attributes {
		if raw, found := strings.CutPrefix(attribute, "header:"); found {
			name := strings.ToLower(raw)
			if _, exists := headers[name]; exists || strings.ContainsAny(name+value, "\x00\r\n") {
				return cpaPinEntry{}, nil, false
			}
			headers[name] = value
			names = append(names, name)
		}
	}
	sort.Strings(names)
	checksum := sha256.New()
	for _, name := range names {
		checksum.Write([]byte(name + "\x00" + headers[name] + "\x00"))
	}
	credential := sha256.Sum256([]byte(key))
	return cpaPinEntry{section, base, hex.EncodeToString(credential[:]), hex.EncodeToString(checksum.Sum(nil)), auth.ID}, names, true
}

func cpaPinVerify(r *http.Request, token string, key []byte, generation, source string, now int64) (cpaPinClaim, bool) {
	claim := cpaPinClaim{}
	if len(token) > 4096 || len(key) != 32 || !cpaPinIsHex(generation, 64) || !cpaPinIsHex(source, 64) {
		return claim, false
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil || !net.ParseIP(host).IsLoopback() {
		return claim, false
	}
	payload, signature, ok := strings.Cut(token, ".")
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte("cpa2sub2api-pin-v1." + payload))
	provided, err := base64.RawURLEncoding.DecodeString(signature)
	if !ok || err != nil || !hmac.Equal(provided, mac.Sum(nil)) {
		return claim, false
	}
	decoded, err := base64.RawURLEncoding.DecodeString(payload)
	if err != nil || json.Unmarshal(decoded, &claim) != nil || claim.Version != 1 ||
		claim.Generation != generation || claim.SourceSHA256 != source || claim.Method != r.Method ||
		claim.RequestURI != r.RequestURI || claim.IssuedAt < now-60 || claim.IssuedAt > now+5 || !cpaPinIsHex(claim.Nonce, 32) {
		return claim, false
	}
	return claim, true
}

func (s *Server) cpa2sub2apiPinMiddleware() gin.HandlerFunc {
	key, _ := hex.DecodeString(os.Getenv("CPA2SUB2API_PINNING_KEY"))
	generation, source := os.Getenv("CPA2SUB2API_PINNING_GENERATION"), os.Getenv("CPA2SUB2API_PINNING_SOURCE_SHA256")
	var replayMu sync.Mutex
	var nextCleanup int64
	replay := map[string]int64{}
	return func(c *gin.Context) {
		r := c.Request
		tokens := r.Header.Values(cpaPinHeader)
		registry := r.URL.Path == cpaPinRegistry
		if len(tokens) == 0 && !registry {
			c.Next()
			return
		}
		r.Header.Del(cpaPinHeader)
		if len(tokens) != 1 {
			c.AbortWithStatus(http.StatusUnauthorized)
			return
		}
		now := time.Now().Unix()
		claim, valid := cpaPinVerify(r, tokens[0], key, generation, source, now)
		if !valid {
			c.AbortWithStatus(http.StatusForbidden)
			return
		}
		replayMu.Lock()
		if now >= nextCleanup {
			for nonce, expiresAt := range replay {
				if expiresAt < now {
					delete(replay, nonce)
				}
			}
			nextCleanup = now + 1
		}
		_, reused := replay[claim.Nonce]
		if reused || len(replay) >= 65536 || s.handlers == nil || s.handlers.AuthManager == nil {
			replayMu.Unlock()
			c.AbortWithStatus(http.StatusForbidden)
			return
		}
		replay[claim.Nonce] = claim.IssuedAt + 60
		replayMu.Unlock()
		manager := s.handlers.AuthManager
		if registry {
			if r.Method != http.MethodGet || claim.RouteID != "registry" || claim.AuthID != "" ||
				claim.CredentialSHA256 != "" || claim.HeadersSHA256 != "" {
				c.AbortWithStatus(http.StatusForbidden)
				return
			}
			entries := []cpaPinEntry{}
			for _, auth := range manager.List() {
				if entry, _, ok := cpaPinAuthEntry(auth); ok {
					entries = append(entries, entry)
				}
			}
			c.AbortWithStatusJSON(http.StatusOK, gin.H{"generation": generation, "source_sha256": source, "entries": entries})
			return
		}
		if !cpaPinIsHex(claim.RouteID, 40) || claim.AuthID == "" {
			c.AbortWithStatus(http.StatusForbidden)
			return
		}
		auth, found := manager.GetByID(claim.AuthID)
		entry, names, ok := cpaPinAuthEntry(auth)
		if !found || !ok || entry.CredentialSHA256 != claim.CredentialSHA256 || entry.HeadersSHA256 != claim.HeadersSHA256 {
			c.AbortWithStatus(http.StatusForbidden)
			return
		}
		for _, name := range append(names, "authorization", "x-api-key", "x-goog-api-key") {
			r.Header.Del(name)
		}
		c.Request = r.WithContext(handlers.WithCPA2Sub2APIPin(r.Context(), entry.AuthID))
		c.Next()
	}
}

//go:build windows

package main

import (
	"strings"
	"testing"
	"time"

	"github.com/microsoft/go-mssqldb/msdsn"
)

// Спільна пам'ять і іменовані канали SQL є лише у Windows; агент теж лише
// там і працює. CI ганяє `go test` під Linux — там цей тест не має сенсу.
func TestDSNParsesToLocalProtocolsOnly(t *testing.T) {
	for _, p := range sqlProtocols {
		cfg, err := msdsn.Parse(sqlDSN(p))
		if err != nil {
			t.Fatalf("%s: DSN не розбирається: %v", p, err)
		}
		if strings.Join(cfg.Protocols, ",") != p {
			t.Errorf("%s: драйвер піде протоколами %v", p, cfg.Protocols)
		}
		if cfg.User != "" || cfg.Database != sqlDatabase || cfg.DialTimeout != 5*time.Second {
			t.Errorf("%s: user=%q db=%q dial=%v", p, cfg.User, cfg.Database, cfg.DialTimeout)
		}
	}
}

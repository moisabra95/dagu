// Copyright (C) 2026 Yota Hamada
// SPDX-License-Identifier: GPL-3.0-or-later

package resource

import (
	"os"
	"testing"
	"time"
)

// The test DSN must point to a disposable database initialized with schema.sql.
func TestPostgresHistory(t *testing.T) {
	dsn := os.Getenv("DAGU_TEST_RESOURCE_PG_DSN")
	if dsn == "" {
		t.Skip("requires a disposable PostgreSQL database")
	}
	open := func() *postgresStore {
		t.Helper()
		s, err := openPostgresStore(dsn, time.Hour)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	writer := open()
	writer.Add(12, 34, 56, 0.5, 100, 34, 1000, 560)
	writer.db.Close()
	reader := open()
	defer reader.db.Close()
	h := reader.GetHistory(time.Minute)
	if len(h.CPU) == 0 || h.CPU[len(h.CPU)-1].Value != 12 || h.DiskUsedBytes != 560 {
		t.Fatalf("unexpected history after reopening: %+v", h)
	}
	if disk, ok := reader.DiskUsedPercent(); !ok || disk != 56 {
		t.Fatalf("disk usage = %v, %v", disk, ok)
	}
	if h := reader.GetHistory(-time.Hour); len(h.CPU) != 0 || h.MemoryTotalBytes != 100 {
		t.Fatalf("unexpected empty-window totals: %+v", h)
	}
}

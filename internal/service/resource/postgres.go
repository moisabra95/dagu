// Copyright (C) 2026 Yota Hamada
// SPDX-License-Identifier: GPL-3.0-or-later

package resource

import (
	"context"
	"database/sql"
	"errors"
	"log/slog"
	"os"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/stdlib"
)

// postgresStore keeps the same sampling and history contract as MemoryStore.
type postgresStore struct {
	db        *sql.DB
	retention time.Duration
}

func openPostgresStore(dsn string, retention time.Duration) (*postgresStore, error) {
	cfg, err := pgx.ParseConfig(dsn)
	if err != nil {
		return nil, errors.New("invalid resource history database configuration")
	}
	if path := os.Getenv("DAGU_RESOURCE_PG_PASSWORD_FILE"); path != "" {
		password, err := os.ReadFile(path)
		if err != nil {
			return nil, err
		}
		cfg.Password = strings.TrimRight(string(password), "\r\n")
	}
	db := stdlib.OpenDB(*cfg)
	db.SetMaxOpenConns(4)
	return &postgresStore{db: db, retention: retention}, nil
}

func (s *postgresStore) Add(cpu, memory, disk, load float64, memTotal, memUsed, diskTotal, diskUsed uint64) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	now := time.Now()
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		slog.Error("Opening resource sample transaction", "error", err)
		return
	}
	defer tx.Rollback()
	_, err = tx.ExecContext(ctx, `INSERT INTO dagu_storage.resource_sample
		(sampled_at,cpu,memory,disk,load,memory_total,memory_used,disk_total,disk_used)
		VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)`, now, cpu, memory, disk, load, memTotal, memUsed, diskTotal, diskUsed)
	if err == nil {
		_, err = tx.ExecContext(ctx, "DELETE FROM dagu_storage.resource_sample WHERE sampled_at < $1", now.Add(-s.retention))
	}
	if err == nil {
		err = tx.Commit()
	}
	if err != nil {
		slog.Error("Saving resource sample", "error", err)
	}
}

func (s *postgresStore) GetHistory(duration time.Duration) *ResourceHistory {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	h := &ResourceHistory{}
	cutoff := time.Now().Add(-duration).Truncate(time.Second)
	// Include the newest sample even outside the window, for the byte totals.
	rows, err := s.db.QueryContext(ctx, `SELECT sampled_at,cpu,memory,disk,load,memory_total,memory_used,disk_total,disk_used
		FROM dagu_storage.resource_sample WHERE sampled_at >= $1 OR sampled_at =
		(SELECT max(sampled_at) FROM dagu_storage.resource_sample) ORDER BY sampled_at,id`, cutoff)
	if err != nil {
		slog.Error("Reading resource history", "error", err)
		return h
	}
	defer rows.Close()
	for rows.Next() {
		var at time.Time
		var cpu, memory, disk, load float64
		if err := rows.Scan(&at, &cpu, &memory, &disk, &load, &h.MemoryTotalBytes, &h.MemoryUsedBytes, &h.DiskTotalBytes, &h.DiskUsedBytes); err != nil {
			slog.Error("Reading resource sample", "error", err)
			return &ResourceHistory{}
		}
		if !at.Before(cutoff) {
			t := at.Unix()
			h.CPU = append(h.CPU, MetricPoint{t, cpu})
			h.Memory = append(h.Memory, MetricPoint{t, memory})
			h.Disk = append(h.Disk, MetricPoint{t, disk})
			h.Load = append(h.Load, MetricPoint{t, load})
		}
	}
	if err := rows.Err(); err != nil {
		slog.Error("Reading resource history", "error", err)
		return &ResourceHistory{}
	}
	return h
}

func (s *postgresStore) DiskUsedPercent() (float64, bool) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	var disk float64
	var known bool
	err := s.db.QueryRowContext(ctx, `SELECT disk,disk_total > 0 FROM dagu_storage.resource_sample
		ORDER BY sampled_at DESC,id DESC LIMIT 1`).Scan(&disk, &known)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		slog.Error("Reading disk usage", "error", err)
	}
	return disk, err == nil && known
}

package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestBackupPathsMustStayInsideMachineFolders(t *testing.T) {
	top := t.TempDir()
	root := filepath.Join(top, "imes-icore")
	own := filepath.Join(top, "imes-icore", "KMill Agent")
	roots := []string{root}
	ok, bad := checkBackupPaths([]string{filepath.Join(root, "Server")}, roots, own)
	if bad != "" || len(ok) != 1 {
		t.Fatalf("тека програми мусить проходити: %v %q", ok, bad)
	}
	for _, p := range []string{
		filepath.Join(top, "Users", "secret.txt"),
		filepath.Join(root, "..", "x"),
		own,
		"relative",
	} {
		if got, bad := checkBackupPaths([]string{filepath.Join(root, "ok"), p}, roots, own); got != nil || bad == "" {
			t.Fatalf("%q мусить відмовити ВЕСЬ запит, а дало %v", p, got)
		}
	}
	if got, bad := checkBackupPaths(nil, roots, own); got != nil || bad == "" {
		t.Fatal("порожній запит — відмова")
	}
}

func TestCollectFiltersByExtensionAndNeverDoublesAFile(t *testing.T) {
	root := filepath.Join(t.TempDir(), "imes-icore")
	mustWrite(t, filepath.Join(root, "Server", "Lib", "ParamSet.ini"), "a=1")
	mustWrite(t, filepath.Join(root, "Server", "cert.pfx"), "KEY")
	mustWrite(t, filepath.Join(root, "Server", "big.log"), "log")
	deadline := time.Now().Add(time.Minute)
	// Тека й її підтека в одному запиті — файл один раз.
	files, _, cut := collectBackup([]string{root, filepath.Join(root, "Server")}, listDir, os.Stat,
		nil, extSet(".log"), "", deadline)
	if cut || len(files) != 2 {
		t.Fatalf("files=%v cut=%v", files, cut)
	}
	only, _, _ := collectBackup([]string{root}, listDir, os.Stat, extSet("pfx, .der"), nil, "", deadline)
	if len(only) != 1 || filepath.Base(only[0].Path) != "cert.pfx" {
		t.Fatalf("only = %v", only)
	}
	one, _, _ := collectBackup([]string{filepath.Join(root, "Server", "Lib", "ParamSet.ini")}, listDir, os.Stat,
		nil, nil, "", deadline)
	if len(one) != 1 || one[0].Size != 3 {
		t.Fatalf("окремий файл: %v", one)
	}
	_, skipped, _ := collectBackup([]string{filepath.Join(root, "gone")}, listDir, os.Stat, nil, nil, "", deadline)
	if len(skipped) != 1 || skipped[0].Reason != "немає" {
		t.Fatalf("зниклий шлях: %v", skipped)
	}
	if _, _, late := collectBackup([]string{root}, listDir, os.Stat, nil, nil, "", time.Now().Add(-time.Second)); !late {
		t.Fatal("минулий дедлайн мусить обірвати обхід")
	}
}

func readZip(t *testing.T, body []byte) (map[string][]byte, map[string]interface{}) {
	t.Helper()
	zr, err := zip.NewReader(bytes.NewReader(body), int64(len(body)))
	if err != nil {
		t.Fatalf("архів не читається: %v", err)
	}
	out := map[string][]byte{}
	for _, f := range zr.File {
		rc, err := f.Open()
		if err != nil {
			t.Fatal(err)
		}
		data, _ := io.ReadAll(rc)
		rc.Close()
		out[f.Name] = data
	}
	var manifest map[string]interface{}
	if raw, ok := out[backupManifestName]; ok {
		if err := json.Unmarshal(raw, &manifest); err != nil {
			t.Fatal(err)
		}
	}
	return out, manifest
}

type brokenReader struct{ n int }

func (b *brokenReader) Read(p []byte) (int, error) {
	if b.n > 0 {
		b.n = 0
		copy(p, "half")
		return 4, nil
	}
	return 0, errors.New("disk gone")
}
func (b *brokenReader) Close() error { return nil }

func TestStreamGivesZipWithHashesAndSaysWhatWasSkipped(t *testing.T) {
	root := filepath.Join(t.TempDir(), "imes-icore")
	good := filepath.Join(root, "ParamSet.ini")
	mustWrite(t, good, "spindle=42")
	locked := filepath.Join(root, "locked.ini")
	mustWrite(t, locked, "x")
	broken := filepath.Join(root, "broken.ini")
	mustWrite(t, broken, "xxxxxxxx")
	before, _ := os.Stat(good)
	files, _, _ := collectBackup([]string{root}, listDir, os.Stat, nil, nil, "", time.Now().Add(time.Minute))
	open := func(path string) (io.ReadCloser, error) {
		switch path {
		case locked:
			return nil, errors.New("sharing violation")
		case broken:
			return &brokenReader{n: 1}, nil
		}
		return openSharedReader(path)
	}
	rec := httptest.NewRecorder()
	streamBackup(rec, files, nil, open)
	if ct := rec.Header().Get("Content-Type"); ct != "application/zip" {
		t.Fatalf("content-type %q", ct)
	}
	entries, manifest := readZip(t, rec.Body.Bytes())
	if manifest == nil || manifest["complete"] != true {
		t.Fatalf("маніфест: %v", manifest)
	}
	if got := string(entries[zipName(good)]); got != "spindle=42" {
		t.Fatalf("вміст %q", got)
	}
	done := manifest["files"].([]interface{})
	if len(done) != 1 {
		t.Fatalf("цілим має бути лише один файл: %v", done)
	}
	sum := sha256.Sum256([]byte("spindle=42"))
	if done[0].(map[string]interface{})["sha256"] != hex.EncodeToString(sum[:]) {
		t.Fatalf("sha256: %v", done[0])
	}
	reasons := map[string]string{}
	for _, s := range manifest["skipped"].([]interface{}) {
		item := s.(map[string]interface{})
		reasons[item["path"].(string)] = item["reason"].(string)
	}
	if !strings.Contains(reasons[locked], "замкнений") || !strings.Contains(reasons[broken], "обірвалось") {
		t.Fatalf("пропущені: %v", reasons)
	}
	after, _ := os.Stat(good)
	if !after.ModTime().Equal(before.ModTime()) {
		t.Fatal("копія змінила файл верстата")
	}
}

func TestZipNameKeepsDriveAndFolders(t *testing.T) {
	if runtimeIsWindows() {
		if got := zipName(`C:\Program Files\imes-icore\a.ini`); got != "C/Program Files/imes-icore/a.ini" {
			t.Fatalf("zipName = %q", got)
		}
	}
	if got := zipName("/opt/imes-icore/a.ini"); got != "opt/imes-icore/a.ini" {
		t.Fatalf("zipName = %q", got)
	}
}

func runtimeIsWindows() bool { return filepath.Separator == '\\' }

// Сторож «лише читання»: у файлі копії немає жодного виклику, що пише,
// перейменовує чи видаляє на диску верстата.
func TestBackupSourceHasNoDiskWrites(t *testing.T) {
	src, err := os.ReadFile("backup.go")
	if err != nil {
		t.Fatal(err)
	}
	forbidden := regexp.MustCompile(`os\.(Create|WriteFile|Remove|RemoveAll|Rename|Mkdir|MkdirAll|OpenFile|Chmod|Chtimes|Truncate|CreateTemp|MkdirTemp)\b`)
	if m := forbidden.Find(src); m != nil {
		t.Fatalf("backup.go пише на диск: %s", m)
	}
}

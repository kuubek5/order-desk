package main

// Копія файлів програми верстата для KuubMill («Обладнання», Ф4) — ЛИШЕ
// ЧИТАННЯ. Власник 01.12.26: «копії верстатів зараз не робляться — агент
// робить сам», і окремо: стратегії й системні файли верстата не змінювати.
//
//   GET /backup?path=<тека чи файл>[&path=…][&only=.pfx,.der][&skip=.log]
//        -> zip-архів цих файлів ПОТОКОМ у відповідь; останнім записом
//           архіву лежить kmill-backup.json: що ввійшло (шлях, розмір, час
//           зміни, sha256), що пропущено й чому, і "complete": true
//   GET /backup?...&list=1
//        -> лише перелік того, що ввійшло б (без читання вмісту)
//
// Які теки копіювати, вирішує KuubMill (рішення людини там, а не в коді
// агента). Агент лише тримає межу:
//   * кожен шлях запиту — усередині тек програм верстата (allowedRoots, ті
//     самі, що в розвідки), поза власною текою агента; хоч один чужий —
//     відмова на весь запит;
//   * нічого не пише на диск верстата: архів збирається прямо у відповідь,
//     тимчасових файлів немає, у цьому файлі немає жодного виклику запису;
//   * файли читаються зі спільним доступом (openShared) — програма верстата
//     може писати й прибирати свої файли під час копії; замкнений файл
//     пропускається з причиною, а не ламає копію;
//   * один обхід за раз (той самий замок, що в розвідки), межі на кількість,
//     обсяг і час обходу, паузи між файлами.

import (
	"archive/zip"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

const (
	backupMaxFiles      = 20000
	backupMaxBytes      = int64(4) << 30
	backupMaxDepth      = 12
	backupWalkDeadline  = 60 * time.Second
	backupWriteDeadline = 2 * time.Minute
	backupPauseEvery    = 32
	backupPause         = 2 * time.Millisecond
	backupManifestName  = "kmill-backup.json"
)

type backupFile struct {
	Path   string `json:"path"`
	Size   int64  `json:"size"`
	MTime  string `json:"mtime"`
	SHA256 string `json:"sha256,omitempty"`
}

type backupSkip struct {
	Path   string `json:"path"`
	Reason string `json:"reason"`
}

// extSet: «.pfx, der» → {".pfx", ".der"}; порожньо — nil (без фільтра).
func extSet(raw string) map[string]bool {
	out := map[string]bool{}
	for _, part := range strings.Split(raw, ",") {
		part = strings.ToLower(strings.TrimSpace(part))
		if part == "" {
			continue
		}
		if !strings.HasPrefix(part, ".") {
			part = "." + part
		}
		out[part] = true
	}
	if len(out) == 0 {
		return nil
	}
	return out
}

func extAllowed(name string, only, skip map[string]bool) bool {
	ext := strings.ToLower(filepath.Ext(name))
	if only != nil && !only[ext] {
		return false
	}
	return !skip[ext]
}

// checkBackupPaths: кожен шлях — абсолютний, усередині тек програми верстата
// й поза власною текою агента. Повертає очищені шляхи або перший чужий.
func checkBackupPaths(raw []string, roots []string, own string) ([]string, string) {
	if len(raw) == 0 {
		return nil, "не вказано жодної теки"
	}
	out := make([]string, 0, len(raw))
	for _, p := range raw {
		clean := filepath.Clean(strings.TrimSpace(p))
		if !within(clean, roots) || (own != "" && within(clean, []string{own})) {
			return nil, p
		}
		out = append(out, clean)
	}
	return out, ""
}

// collectBackup обходить запитані теки (або бере файл) і збирає перелік без
// читання вмісту. Перетини шляхів (тека й її підтека) не дублюють файл.
func collectBackup(paths []string, list lister, stat func(string) (os.FileInfo, error),
	only, skip map[string]bool, own string, deadline time.Time) ([]backupFile, []backupSkip, bool) {
	type step struct {
		path  string
		depth int
	}
	seen := map[string]bool{}
	files := []backupFile{}
	skipped := []backupSkip{}
	var total int64
	add := func(path string, size int64, mtime time.Time) bool {
		key := strings.ToLower(path)
		if seen[key] {
			return true
		}
		seen[key] = true
		if len(files) >= backupMaxFiles || total+size > backupMaxBytes {
			return false
		}
		total += size
		files = append(files, backupFile{Path: path, Size: size, MTime: mtime.Format(time.RFC3339)})
		return true
	}
	for _, root := range paths {
		info, err := stat(root)
		if err != nil {
			skipped = append(skipped, backupSkip{root, "немає"})
			continue
		}
		if !info.IsDir() {
			if extAllowed(root, only, skip) && !add(root, info.Size(), info.ModTime()) {
				return files, skipped, true
			}
			continue
		}
		queue := []step{{root, 0}}
		for len(queue) > 0 {
			if time.Now().After(deadline) {
				return files, skipped, true
			}
			current := queue[0]
			queue = queue[1:]
			entries, err := list(current.path)
			if err != nil {
				skipped = append(skipped, backupSkip{current.path, "тека не читається"})
				continue
			}
			for i, e := range entries {
				if i%backupPauseEvery == backupPauseEvery-1 {
					time.Sleep(backupPause)
				}
				full := filepath.Join(current.path, e.Name)
				if e.IsDir {
					if e.Skip || skipDirs[strings.ToLower(e.Name)] || current.depth+1 > backupMaxDepth {
						continue
					}
					if own != "" && samePath(full, own) {
						continue
					}
					queue = append(queue, step{full, current.depth + 1})
					continue
				}
				if e.Skip || !extAllowed(e.Name, only, skip) {
					continue
				}
				if !add(full, e.Size, e.MTime) {
					return files, skipped, true
				}
			}
		}
	}
	sort.Slice(files, func(i, j int) bool { return strings.ToLower(files[i].Path) < strings.ToLower(files[j].Path) })
	return files, skipped, false
}

// zipName: `C:\Program Files\imes-icore\a.ini` → `C/Program Files/imes-icore/a.ini`.
func zipName(path string) string {
	name := filepath.ToSlash(path)
	name = strings.Replace(name, ":", "", 1)
	return strings.TrimLeft(name, "/")
}

func handleBackup(w http.ResponseWriter, r *http.Request) {
	if isPaused() {
		http.Error(w, "спостереження призупинено на верстаті", http.StatusServiceUnavailable)
		return
	}
	if !discoverBusy.TryLock() {
		http.Error(w, "обхід уже йде", http.StatusTooManyRequests)
		return
	}
	defer discoverBusy.Unlock()
	q := r.URL.Query()
	own := exeDir()
	paths, bad := checkBackupPaths(q["path"], allowedRoots(parentDirs(), listDir, own), own)
	if paths == nil {
		http.Error(w, "поза теками програми верстата: "+bad, http.StatusForbidden)
		return
	}
	only, skip := extSet(q.Get("only")), extSet(q.Get("skip"))
	started := time.Now()
	files, skipped, truncated := collectBackup(paths, listDir, os.Stat, only, skip, own, started.Add(backupWalkDeadline))
	if truncated {
		http.Error(w, "забагато файлів чи обсягу для однієї копії — звузити перелік тек", http.StatusRequestEntityTooLarge)
		return
	}
	if q.Get("list") != "" {
		var total int64
		for _, f := range files {
			total += f.Size
		}
		writeJSON(w, map[string]interface{}{
			"files": files, "skipped": skipped, "count": len(files), "bytes": total,
			"elapsed_ms": time.Since(started).Milliseconds(),
		})
		return
	}
	streamBackup(w, files, skipped, openSharedReader)
}

func openSharedReader(path string) (io.ReadCloser, error) { return openShared(path) }

// streamBackup пише zip у відповідь. Почавши потік, код відповіді вже не
// змінити, тож про повноту каже маніфест у кінці архіву: немає його або
// "complete" не true — копія обірвалась, і KuubMill її не зберігає.
func streamBackup(w http.ResponseWriter, files []backupFile, skipped []backupSkip, open func(string) (io.ReadCloser, error)) {
	rc := http.NewResponseController(w)
	_ = rc.SetWriteDeadline(time.Now().Add(backupWriteDeadline))
	w.Header().Set("Content-Type", "application/zip")
	w.Header().Set("Cache-Control", "no-store")
	zw := zip.NewWriter(w)
	done := make([]backupFile, 0, len(files))
	buf := make([]byte, 256<<10)
	for i, f := range files {
		if i%backupPauseEvery == backupPauseEvery-1 {
			time.Sleep(backupPause)
		}
		src, err := open(f.Path)
		if err != nil {
			skipped = append(skipped, backupSkip{f.Path, "не відкрився (замкнений)"})
			continue
		}
		mtime, _ := time.Parse(time.RFC3339, f.MTime)
		hdr := &zip.FileHeader{Name: zipName(f.Path), Method: zip.Deflate, Modified: mtime}
		dst, err := zw.CreateHeader(hdr)
		if err != nil {
			src.Close()
			return // з'єднання обірвалось — маніфесту не буде, і це чесно
		}
		hash := sha256.New()
		var n int64
		for {
			_ = rc.SetWriteDeadline(time.Now().Add(backupWriteDeadline))
			k, rerr := src.Read(buf)
			if k > 0 {
				hash.Write(buf[:k])
				if _, werr := dst.Write(buf[:k]); werr != nil {
					src.Close()
					return
				}
				n += int64(k)
			}
			if rerr == io.EOF {
				break
			}
			if rerr != nil {
				// Файл лишився в архіві частково — маніфест каже про це
				// прямо, і KuubMill не покаже такий файл цілим.
				skipped = append(skipped, backupSkip{f.Path, "обірвалось читання"})
				n = -1
				break
			}
		}
		src.Close()
		if n < 0 {
			continue
		}
		f.Size = n
		f.SHA256 = hex.EncodeToString(hash.Sum(nil))
		done = append(done, f)
	}
	host, _ := os.Hostname()
	manifest, _ := json.Marshal(map[string]interface{}{
		"agent_version": Version, "hostname": host,
		"made_at": time.Now().Format(time.RFC3339),
		"files":   done, "skipped": skipped, "complete": true,
	})
	if dst, err := zw.Create(backupManifestName); err == nil {
		_, _ = dst.Write(manifest)
	}
	_ = zw.Close()
}

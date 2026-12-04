// KMill machine agent — a tiny, view-only HTTP server that runs on each
// milling-machine PC (RemiCORE / imes-icore). The KMill CRM PULLS from it
// (the CRM binds to 127.0.0.1 only, so it reaches OUT to the machine, exactly
// like the existing VNC path) and OCRs the returned frame.
//
// Two run modes:
//
//   kmill-agent.exe -serve   — background capture server (the scheduled task
//                              runs this). Requires a token in agent.json.
//   kmill-agent.exe -setup   — opens a local settings page in the browser:
//                              type token / name / display, read this PC's IP
//                              and the ready-to-paste CRM address, see a live
//                              frame, Save (registers autostart + restarts).
//   kmill-agent.exe          — no args: same as -setup (so a double-click on
//                              the exe opens the settings menu).
//
// Design goals: single static .exe, no runtime, Windows 7/8/10/11, near-zero
// idle load, nothing "calls home" on its own.
//
// Capture endpoints (all except /healthz require the shared token):
//   GET /healthz                 -> "ok"                (liveness, no auth)
//   GET /status                  -> JSON {name,hostname,displays,version,time}
//   GET /capture[?display=N]     -> image/png            (a full display frame)
//   GET /titles                  -> JSON {titles}        (visible window titles)
//   GET /discover[?tops=1]       -> JSON file listing of machine-software folders
//   GET /peek?path=...           -> JSON head of one text file (read-only, see discover.go)
//
// Auth: header `X-Agent-Token: <token>` or `?token=<token>` (constant-time).
package main

import (
	"bytes"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"image/png"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
	stdutf16 "unicode/utf16"

	"github.com/kbinani/screenshot"
)

// Version is stamped at build time via -ldflags "-X main.Version=...".
var Version = "dev"

// Пауза спостереження — перемикається з трею. Поки ввімкнена, агент НЕ віддає
// кадр і не називає програму: людина за верстатом має мати змогу тимчасово
// закрити свій екран, не викликаючи адміна й не вбиваючи процес. CRM при цьому
// чесно показує «немає зв'язку», а не застиглий старий кадр.
var paused atomic.Bool

func isPaused() bool { return paused.Load() }

func togglePaused() {
	paused.Store(!paused.Load())
	log.Printf("спостереження: %s", map[bool]string{true: "призупинено", false: "активне"}[paused.Load()])
	updateTrayIcon()
}

// taskName is the Task Scheduler entry that starts the agent at logon.
const taskName = "KMillAgent"

// Скільки чекати між спробами, коли щось іще не готове. Агент живе на ПК у
// цеху без нагляду, тож будь-яка «остаточна» помилка мусить бути тимчасовою.
const (
	configWaitInterval  = 10 * time.Second // конфіг ще не написали / він битий
	listenRetryInterval = 5 * time.Second  // порт зайнятий / мережа не піднялась
	maxConcurrentGrabs  = 2                // одночасних знімків екрана
	maxLogBytes         = 8 << 20          // 8 МБ на лог, далі ротація
	heartbeatInterval   = 30 * time.Minute // рядок «живий» у лозі
)

// setupAddr is the loopback-only address the settings page listens on. It is
// deliberately different from the capture port so the settings page can run
// while the background task already holds the capture port.
const setupAddr = "127.0.0.1:8766"

// Config is read from agent.json next to the exe (override with -config).
type Config struct {
	Bind    string `json:"bind"`    // listen address, e.g. "0.0.0.0:8765"
	Token   string `json:"token"`   // shared secret the CRM must present
	Display int    `json:"display"` // default display index (0 = primary)
	Name    string `json:"name"`    // optional human label for this machine
}

func defaultConfig() Config { return Config{Bind: "0.0.0.0:8765", Display: 0} }

func loadConfig(path string) (Config, error) {
	cfg := defaultConfig()
	b, err := os.ReadFile(path)
	if err != nil {
		return cfg, err
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		return cfg, fmt.Errorf("parse %s: %w", path, err)
	}
	if cfg.Bind == "" {
		cfg.Bind = "0.0.0.0:8765"
	}
	return cfg, nil
}

func saveConfig(path string, cfg Config) error {
	b, err := json.MarshalIndent(cfg, "", "  ")
	if err != nil {
		return err
	}
	// Write atomically: temp file + rename, so a crash never leaves a half file.
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// port returns the numeric port from a bind string ("0.0.0.0:8765" -> "8765").
func portOf(bind string) string {
	if i := strings.LastIndex(bind, ":"); i >= 0 {
		return bind[i+1:]
	}
	return "8765"
}

// randomToken returns a 32-char hex string (16 random bytes).
func randomToken() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "changeme-" + strconv.FormatInt(time.Now().UnixNano(), 16)
	}
	return hex.EncodeToString(b)
}

// localIPv4s returns this PC's non-loopback IPv4 addresses (for the CRM URL).
func localIPv4s() []string {
	var out []string
	ifaces, err := net.Interfaces()
	if err != nil {
		return out
	}
	for _, ifc := range ifaces {
		if ifc.Flags&net.FlagUp == 0 || ifc.Flags&net.FlagLoopback != 0 {
			continue
		}
		addrs, _ := ifc.Addrs()
		for _, a := range addrs {
			var ip net.IP
			switch v := a.(type) {
			case *net.IPNet:
				ip = v.IP
			case *net.IPAddr:
				ip = v.IP
			}
			if ip == nil || ip.IsLoopback() {
				continue
			}
			if v4 := ip.To4(); v4 != nil {
				out = append(out, v4.String())
			}
		}
	}
	return out
}

// exeDir / exePath — ВСТАНОВЛЕНИЙ exe (Program Files), навіть коли цей процес
// є оновленою версією з теки користувача (selfupdate.go). Від них беруться
// конфіг, автозапуск, ярлик і запуск з правами адміністратора, а все це мусить
// вказувати на встановлений файл: записати в автозапуск шлях до оновлення
// означало б обійти запускач із його перевіркою підпису.
func exeDir() string {
	return filepath.Dir(exePath())
}

func exePath() string {
	if launcherPath != "" {
		return launcherPath
	}
	p, _ := os.Executable()
	return p
}

// Куди насправді пишеться лог і що не вдалось по дорозі. Рядок «лог: …» іде
// в сам лог уже ПІСЛЯ перевірки на дубль (runServe), щоб сторожова задача, яка
// щохвилини піднімає зайвий екземпляр, не засмічувала його стартами.
var (
	logPathUsed     string
	logOpenFailures []string
)

// logDirs — теки для логу в порядку спроби.
//
// Досі лог жив лише поруч з exe, тобто в Program Files. Але агент навмисно
// працює БЕЗ прав адміністратора (задача автозапуску — LeastPrivilege), а
// звичайний процес у Program Files писати не може, і помилку відкриття ніхто не
// бачив. Лог писався лише після запуску інсталятором з правами — на 150i
// останній рядок був 05.09.26 01:46 (падіння), далі п'ять днів тиші при живому
// агенті, і ранкові обриви 10.09 не лишили жодного сліду.
//
//  1. %ProgramData%\KMill Agent — інсталятор дає звичайним користувачам право
//     писати саме сюди ([Dirs] у installer.iss); один лог для всіх запусків.
//  2. Тека exe — там, де лог був досі (елевейтед-запуск, портативна копія).
//  3. %LOCALAPPDATA%\KMill Agent — останній рубіж: своя тека користувача
//     доступна завжди, навіть якщо агента поставили без інсталятора.
//
// Права на Program Files навмисно НЕ розширюємо: exe звідти запускається й з
// правами адміністратора, і відкрити туди запис означало б дати звичайному
// користувачеві підмінити програму, яку потім запустить адмін.
func logDirs() []string {
	var dirs []string
	if d := os.Getenv("ProgramData"); d != "" {
		dirs = append(dirs, filepath.Join(d, "KMill Agent"))
	}
	dirs = append(dirs, exeDir())
	if d := os.Getenv("LOCALAPPDATA"); d != "" {
		dirs = append(dirs, filepath.Join(d, "KMill Agent"))
	}
	return dirs
}

// openLog відкриває лог у першій теці, де це вдається, з простою ротацією:
// агент живе місяцями без нагляду, а затяжна проблема сипле рядки безперервно.
// Одна попередня копія лишається — саме в ній буде початок проблеми.
func openLog() (*os.File, string, []string) {
	var failed []string
	for _, dir := range logDirs() {
		_ = os.MkdirAll(dir, 0755)
		path := filepath.Join(dir, "kmill-agent.log")
		if st, err := os.Stat(path); err == nil && st.Size() > maxLogBytes {
			_ = os.Remove(path + ".1")
			_ = os.Rename(path, path+".1")
		}
		f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0644)
		if err == nil {
			return f, path, failed
		}
		failed = append(failed, fmt.Sprintf("%s: %v", path, err))
	}
	return nil, "", failed
}

func main() {
	cfgPath := flag.String("config", filepath.Join(exeDir(), "agent.json"), "path to agent.json")
	serve := flag.Bool("serve", false, "run the background capture server (used by the scheduled task)")
	// -setup is accepted for clarity but no-args already opens the settings page,
	// so the flag is registered only to be a valid argument.
	_ = flag.Bool("setup", false, "open the settings page in the browser")
	install := flag.Bool("install", false, "one elevated pass: config+token, autostart, firewall, start (installer runs this)")
	elevated := flag.Bool("elevated", false, "internal: set after relaunching with admin rights")
	launcher := flag.String("launcher", "", "internal: path of the installed exe when this process is a self-updated version")
	flag.Parse()

	// Лог у файл (реліз ховає консоль) — у першій теці, де вдається писати,
	// з ротацією (див. logDirs / openLog). Без обмеження розміру лог поступово
	// заповнив би диск ПК верстата — того самого, на якому фрезерують.
	if f, path, failed := openLog(); f != nil {
		// Аварійний вихід теж у файл: паніка Go пише напряму в stderr, а він
		// у windowsgui-процесі веде в нікуди — тобто кожен крах агента досі був
		// безслідним.
		captureStderr(f)
		// Лише файл, БЕЗ io.MultiWriter(os.Stderr, f). MultiWriter зупиняється
		// на першій помилці й далі по списку не пише, а в процесі без консолі,
		// якого піднімає планувальник, stderr — порожній дескриптор: запис у
		// нього падав, і до файлу не доходив жоден рядок (відтворено 10.09.26
		// запуском без успадкованих дескрипторів — файл є, порожній). Копія в
		// консоль не губиться: captureStderr і так спрямував stderr сюди ж.
		log.SetOutput(f)
		logPathUsed = path
		logOpenFailures = failed
	}

	if *install {
		runInstall(*cfgPath)
		return
	}
	if *serve {
		// Прапорець -launcher діє лише тут: режими з правами адміністратора
		// завжди виконує встановлений exe, оновлень вони не бачать.
		useLauncherPath(*launcher)
		cfg := waitForConfig(*cfgPath)
		// Зайвий екземпляр іде ТИХО — до першого рядка в лозі й ДО пошуку
		// оновлень. Сторожова задача щохвилини піднімає агента наосліп
		// (taskXML), і коли живий уже слухає, новий мусить просто зникнути.
		// Досі дубль встигав записати «serving on» і «уже обслуговує живий
		// агент — виходжу»; це не засмічувало лог лише тому, що лог узагалі не
		// писався (див. logDirs). Перевірка після невдалого bind у runServe
		// лишається — вона ловить гонку двох одночасних стартів.
		if healthyAgentOn(cfg.Bind) {
			os.Exit(0)
		}
		if !isPayload() {
			// Повертається лише коли придатного оновлення немає.
			runPayloadIfAny(*cfgPath, cfg)
		}
		runServe(*cfgPath, cfg)
		return
	}
	// No -serve → settings menu (default, so a double-click opens it too).
	runSetup(*cfgPath, *elevated)
}

// ---------------------------------------------------------------------------
// Background capture server (the scheduled task runs `-serve`).
// ---------------------------------------------------------------------------

// waitForConfig чекає на придатний конфіг.
//
// Битий/зниклий конфіг НЕ вбиває агента. Раніше тут стояв log.Fatalf, і
// це означало: антивірус поклав agent.json у карантин — агент помирає при
// кожному вході, планувальник перезапускає його раз на хвилину 999 разів,
// і верстат зникає з CRM назавжди без жодного сліду на екрані. Агент живе
// на ПК у цеху, куди ніхто не ходить, тож самозцілення тут важливіше за
// «чесно впасти»: чекаємо, поки конфіг зʼявиться (його пише -setup або
// -install), і піднімаємось самі.
func waitForConfig(cfgPath string) Config {
	for {
		loaded, err := loadConfig(cfgPath)
		if err == nil && loaded.Token != "" {
			return loaded
		}
		if err != nil {
			log.Printf("config error: %v — чекаю на %s", err, cfgPath)
		} else {
			log.Printf("config error: 'token' not set in %s — чекаю", cfgPath)
		}
		time.Sleep(configWaitInterval)
	}
}

func runServe(cfgPath string, cfg Config) {
	if logPathUsed != "" {
		log.Printf("лог: %s", logPathUsed)
	}
	for _, why := range logOpenFailures {
		log.Printf("лог не відкрився: %s", why)
	}

	// Паніка в ОДНОМУ запиті не сміє вбивати процес: HTTP-сервер знімків і
	// трей живуть в одному процесі, тож дивна поведінка GDI на конкретній
	// збірці Windows 7 забирала б із собою весь моніторинг верстата.
	guard := func(next http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			defer func() {
				if rec := recover(); rec != nil {
					log.Printf("паніка в %s: %v", r.URL.Path, rec)
					http.Error(w, "internal", http.StatusInternalServerError)
				}
			}()
			next(w, r)
		}
	}

	authed := func(next http.HandlerFunc) http.HandlerFunc {
		return guard(func(w http.ResponseWriter, r *http.Request) {
			t := r.Header.Get("X-Agent-Token")
			if t == "" {
				t = r.URL.Query().Get("token")
			}
			if subtle.ConstantTimeCompare([]byte(t), []byte(cfg.Token)) != 1 {
				http.Error(w, "forbidden", http.StatusForbidden)
				return
			}
			next(w, r)
		})
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, "ok")
	})
	mux.HandleFunc("/status", authed(func(w http.ResponseWriter, r *http.Request) {
		host, _ := os.Hostname()
		writeJSON(w, map[string]interface{}{
			"name":     cfg.Name,
			"hostname": host,
			"displays": screenshot.NumActiveDisplays(),
			"version":  Version,
			"time":     time.Now().Format(time.RFC3339),
			// Самооновлення (selfupdate.go): CRM за цими полями вирішує, чи
			// можна слати нову версію, і показує, чому остання не прижилась.
			"pid":             os.Getpid(),
			"built":           buildStamp(),
			"self_update":     true,
			"updated":         isPayload(),
			"builtin_version": builtinVersion(),
			"elevated":        runsElevated(),
			"update_note":     getUpdateNote(),
		})
	}))
	mux.HandleFunc("/capture", authed(func(w http.ResponseWriter, r *http.Request) {
		if isPaused() {
			http.Error(w, "спостереження призупинено на верстаті", http.StatusServiceUnavailable)
			return
		}
		captureToResponse(w, r, cfg.Display)
	}))
	// Заголовки вікон: у заголовку RemiCORE лежить повне ім'я .iso-програми,
	// а в ньому дата+час = Sum3D ID. Читаємо ТЕКСТОМ, не OCR — точно й дешево.
	mux.HandleFunc("/titles", authed(func(w http.ResponseWriter, r *http.Request) {
		if isPaused() {
			http.Error(w, "спостереження призупинено на верстаті", http.StatusServiceUnavailable)
			return
		}
		writeJSON(w, map[string]interface{}{"titles": visibleWindowTitles()})
	}))
	// Розвідка файлів програми верстата — лише читання (discover.go).
	mux.HandleFunc("/discover", authed(handleDiscover))
	mux.HandleFunc("/peek", authed(handlePeek))
	// База SmartControl — лише читання, фіксовані запити (sqlprobe.go, 04.12.26).
	mux.HandleFunc("/sqlprobe", authed(handleSQLProbe))
	// Копія тек програми верстата для KuubMill — лише читання (backup.go).
	mux.HandleFunc("/backup", authed(handleBackup))
	// Нова версія агента від CRM — лише з дійсним підписом (selfupdate.go).
	mux.HandleFunc("/update", authed(handleUpdate))

	// Also serve the settings menu on loopback 8766 so 127.0.0.1:8766 ALWAYS
	// works while the agent runs — no separate shortcut needed, and Save runs
	// inside this (elevated) process so it can register autostart/firewall.
	go func() {
		// Таймаути й ретрай — ті самі, що на основному сервері. Без таймаутів
		// повільний локальний клієнт вішав горутину назавжди, а без ретраю
		// одна транзієнтна помилка bind робила 127.0.0.1:8766 недоступним до
		// перезапуску процесу (асиметрія з capture-сервером, рев'ю 04.09.26).
		for {
			setup := &http.Server{
				Addr:              setupAddr,
				Handler:           newSetupMux(cfgPath, false),
				ReadHeaderTimeout: 5 * time.Second,
				ReadTimeout:       10 * time.Second,
				WriteTimeout:      30 * time.Second,
				IdleTimeout:       60 * time.Second,
			}
			if err := setup.ListenAndServe(); err != nil {
				log.Printf("settings menu not served on %s: %v — retry", setupAddr, err)
			}
			time.Sleep(listenRetryInterval)
		}
	}()

	log.Printf("kmill-agent %s serving on %s (display %d)", Version, cfg.Bind, cfg.Display)
	// ПУЛЬС. Досі лог мав самі рядки старту, тож на питання «а чи був агент
	// живий о 02:45, коли CRM його втратила» відповіді не було — доводилось
	// іти до ПК верстата (бойовий випадок 04.09.26: ping проходив, порт мовчав
	// таймаутом, і без пульсу «мертвий агент» і «блокує брандмауер» ззовні
	// виглядають однаково). Раз на 30 хв рядок із лічильником запитів: якщо
	// пульс є, а CRM кадрів не отримує — винна мережа, а не агент.
	go func() {
		for {
			time.Sleep(heartbeatInterval)
			last := "ще не було"
			if v := lastCaptureAt.Load(); v != nil {
				last = v.(time.Time).Format("15:04:05")
			}
			log.Printf("живий · кадрів віддано: %d · останній: %s",
				capturesServed.Load(), last)
		}
	}()
	srv := &http.Server{
		Addr:         cfg.Bind,
		Handler:      mux,
		ReadTimeout:  10 * time.Second,
		WriteTimeout: 30 * time.Second,
		IdleTimeout:  60 * time.Second,
	}
	liveServer.Store(srv)
	// HTTP — у горутині, трей тримає ГОЛОВНИЙ потік: цикл повідомлень Windows
	// мусить жити саме там. «Вийти» в треї зупиняє процес цілком.
	//
	// НЕ Fatalf на помилці Serve. На верстатному ПК мережа зникає й вертається
	// (кабель, світч, засинання NIC), і на Windows слухаючий сокет від цього
	// ламається — ListenAndServe повертає помилку. Раніше тут процес умирав, а
	// автозапуск (schtasks /sc onlogon) підіймав його лише при НАСТУПНОМУ вході,
	// тож верстат лишався «offline» до логіну. Тепер сервер сам перепідключається:
	// коли мережа вертається, re-listen вдається, і CRM знову його бачить —
	// без жодного ручного втручання.
	go func() {
		for {
			err := srv.ListenAndServe()
			if err == http.ErrServerClosed {
				return // штатна зупинка (не трапляється тут, але коректно)
			}
			// Порт зайнятий ЖИВИМ агентом — значить нас підняли зайвий раз
			// (сторожова задача, ярлик і ключ реєстру можуть спрацювати разом).
			// Тихо виходимо: без цього дубль крутився б у циклі вічно, дописуючи
			// лог і плутаючи діагностику.
			if healthyAgentOn(cfg.Bind) {
				log.Printf("порт %s уже обслуговує живий агент — виходжу", cfg.Bind)
				os.Exit(0)
			}
			log.Printf("сервер зупинився (%v) — перезапуск слухача за 5 с", err)
			time.Sleep(listenRetryInterval)
			// Той самий srv після Serve вважається завершеним; новий екземпляр
			// на ту саму адресу переслуховує порт, щойно мережа дозволить.
			srv = &http.Server{
				Addr:         cfg.Bind,
				Handler:      mux,
				ReadTimeout:  10 * time.Second,
				WriteTimeout: 30 * time.Second,
				IdleTimeout:  60 * time.Second,
			}
			liveServer.Store(srv)
		}
	}()
	// Трей — на ГОЛОВНІЙ горутині (цикл повідомлень Windows цього вимагає), і
	// саме тому його падіння забирало весь процес разом із сервером знімків.
	// Оболонка перетворює це на «трей зник, HTTP лишився» — гірше за іконку,
	// але незрівнянно краще за мертвий верстат у CRM.
	func() {
		defer func() {
			if rec := recover(); rec != nil {
				log.Printf("паніка в треї: %v — сервер знімків працює далі", rec)
			}
		}()
		runTray(func() { log.Printf("вихід із трею") })
	}()
	// Трей недоступний (немає сесії робочого столу) або впав — не залишати
	// процес без роботи: тримаємо HTTP далі, як і до появи іконки.
	select {}
}

// healthyAgentOn каже, чи на цьому порту вже відповідає СПРАВНИЙ агент.
//
// Потрібне сторожу: підняти агента можуть чотири різні шляхи (задача при
// вході, сторожова задача за розкладом, ярлик автозавантаження, ключ реєстру),
// і всі вони спрацьовують незалежно. Дубль мусить вміти тихо піти, інакше він
// вічно крутиться на невдалому bind. Перевіряємо саме /healthz, а не сам факт
// зайнятого порту: порт міг зайняти будь-що інше, і тоді відступати не можна.
func healthyAgentOn(bind string) bool {
	client := &http.Client{Timeout: 2 * time.Second}
	resp, err := client.Get("http://127.0.0.1:" + portOf(bind) + "/healthz")
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64))
	return resp.StatusCode == http.StatusOK && strings.TrimSpace(string(body)) == "ok"
}

// grabSlots обмежує ОДНОЧАСНІ знімки. Знімок — це BitBlt повного екрана плюс
// png.Encode, тобто дорога GDI+CPU операція, і робиться вона на ПК, який у цей
// самий момент фрезерує. Без обмеження CRM, відкрита сторінка налаштувань з
// прев'ю і повторний запит після таймауту складались у кілька паралельних
// знімків (рев'ю 04.09.26). Двох достатньо: більше однаково не пришвидшить —
// вузьке місце в GDI.
var grabSlots = make(chan struct{}, maxConcurrentGrabs)

// Лічильники для пульсу: скільки кадрів віддано й коли востаннє.
var (
	capturesServed atomic.Int64
	lastCaptureAt  atomic.Value // time.Time
)

// captureToResponse grabs the frame for the requested (or default) display and
// writes it as PNG.
func captureToResponse(w http.ResponseWriter, r *http.Request, def int) {
	// Не чекаємо в черзі нескінченно: краще чесно відмовити, ніж накопичувати
	// запити. CRM сприйме це як звичайну мережеву відмову й спробує на
	// наступному тіку — через 5 секунд.
	select {
	case grabSlots <- struct{}{}:
		defer func() { <-grabSlots }()
	case <-time.After(3 * time.Second):
		http.Error(w, "верстат зайнятий знімком — спробуйте ще раз", http.StatusServiceUnavailable)
		return
	}

	n := screenshot.NumActiveDisplays()
	if n <= 0 {
		http.Error(w, "no active displays", http.StatusServiceUnavailable)
		return
	}
	disp := def
	if q := r.URL.Query().Get("display"); q != "" {
		if v, err := strconv.Atoi(q); err == nil {
			disp = v
		}
	}
	if disp < 0 || disp >= n {
		disp = 0
	}
	img, err := screenshot.CaptureRect(screenshot.GetDisplayBounds(disp))
	if err != nil {
		log.Printf("capture failed: %v", err)
		http.Error(w, "capture failed", http.StatusInternalServerError)
		return
	}
	var buf bytes.Buffer
	if err := png.Encode(&buf, img); err != nil {
		http.Error(w, "encode failed", http.StatusInternalServerError)
		return
	}
	capturesServed.Add(1)
	lastCaptureAt.Store(time.Now())
	w.Header().Set("Content-Type", "image/png")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(buf.Bytes())
}

func writeJSON(w http.ResponseWriter, v interface{}) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

// ---------------------------------------------------------------------------
// Settings menu (`-setup`) — a small local web page.
// ---------------------------------------------------------------------------

// newSetupMux builds the settings-menu handlers. `allowQuit` is true only for
// the standalone -setup process (its /quit may exit); when the background
// -serve hosts the menu, quit must NOT kill the agent, so it is a no-op there.
func newSetupMux(cfgPath string, allowQuit bool) *http.ServeMux {
	mux := http.NewServeMux()

	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, setupHTML)
	})

	mux.HandleFunc("/info", func(w http.ResponseWriter, r *http.Request) {
		cur, _ := loadConfig(cfgPath)
		if cur.Token == "" {
			cur.Token = randomToken()
		}
		host, _ := os.Hostname()
		installed, running := taskState()
		owner, anyUser, shortcut, runKey := autostartHealth()
		writeJSON(w, map[string]interface{}{
			"token":         cur.Token,
			"name":          cur.Name,
			"display":       cur.Display,
			"port":          portOf(cur.Bind),
			"hostname":      host,
			"ips":           localIPv4s(),
			"displays":      screenshot.NumActiveDisplays(),
			"version":       Version,
			"admin":         isAdmin(),
			"taskInstalled": installed,
			"taskRunning":   running,
			"taskOwner":     owner,
			"taskAnyUser":   anyUser,
			"startupLnk":    shortcut,
			"runKey":        runKey,
		})
	})

	mux.HandleFunc("/preview", func(w http.ResponseWriter, r *http.Request) {
		cur, _ := loadConfig(cfgPath)
		captureToResponse(w, r, cur.Display)
	})

	mux.HandleFunc("/save", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST only", http.StatusMethodNotAllowed)
			return
		}
		var in struct {
			Token   string `json:"token"`
			Name    string `json:"name"`
			Display int    `json:"display"`
			Port    string `json:"port"`
		}
		if err := json.NewDecoder(r.Body).Decode(&in); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": "невірні дані форми"})
			return
		}
		in.Token = strings.TrimSpace(in.Token)
		if len(in.Token) < 8 {
			writeJSON(w, map[string]interface{}{"ok": false, "error": "токен закороткий (мін. 8 символів)"})
			return
		}
		port := strings.TrimSpace(in.Port)
		if port == "" {
			port = "8765"
		}
		if _, err := strconv.Atoi(port); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": "порт має бути числом"})
			return
		}
		newCfg := Config{
			Bind:    "0.0.0.0:" + port,
			Token:   in.Token,
			Display: in.Display,
			Name:    strings.TrimSpace(in.Name),
		}
		if err := saveConfig(cfgPath, newCfg); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": "не вдалось зберегти agent.json: " + err.Error()})
			return
		}
		var warns []string
		if err := registerTask(); err != nil {
			warns = append(warns, "автозапуск не зареєстровано: "+err.Error())
		}
		if err := openFirewall(port); err != nil {
			warns = append(warns, "правило брандмауера не додано: "+err.Error())
		}
		if err := restartTask(); err != nil {
			warns = append(warns, "агент не перезапущено: "+err.Error())
		}
		writeJSON(w, map[string]interface{}{"ok": true, "warnings": warns})
	})

	mux.HandleFunc("/quit", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]interface{}{"ok": true})
		if allowQuit {
			go func() { time.Sleep(300 * time.Millisecond); os.Exit(0) }()
		}
	})

	return mux
}

// runSetup opens the settings menu in a browser. Since the background -serve
// now also serves the menu on 8766, this usually finds the port busy and just
// points the browser at the already-running page — no elevation dance needed.
func runSetup(cfgPath string, elevated bool) {
	url := "http://" + setupAddr + "/"
	ln, err := net.Listen("tcp", setupAddr)
	if err != nil {
		// The background agent already serves the menu — just open it.
		log.Printf("menu already served (%v); opening browser", err)
		openBrowser(url)
		return
	}
	// No background agent holding the port: this standalone process serves the
	// menu itself. Elevate so Save can register autostart / firewall.
	if !elevated && !isAdmin() {
		if err := relaunchElevated("-setup", "-elevated"); err == nil {
			_ = ln.Close()
			return // the elevated copy takes over
		}
		log.Printf("could not elevate; Save may fail to register autostart")
	}
	log.Printf("kmill-agent %s settings on %s", Version, url)
	openBrowser(url)
	log.Fatal(http.Serve(ln, newSetupMux(cfgPath, true)))
}

// runInstall does the whole first-time setup in ONE elevated pass (the
// installer runs it): create config with a token if missing, register the
// autostart task, open the firewall, and start the agent now. No manual
// «Зберегти», no per-click UAC. Writes the token + CRM address to a file the
// installer shows, so the operator only has to paste them into KMill.
func runInstall(cfgPath string) {
	cfg, err := loadConfig(cfgPath)
	if err != nil {
		cfg = defaultConfig()
	}
	if cfg.Token == "" {
		cfg.Token = randomToken()
	}
	if strings.TrimSpace(cfg.Name) == "" {
		if host, e := os.Hostname(); e == nil {
			cfg.Name = host
		}
	}
	if cfg.Bind == "" {
		cfg.Bind = "0.0.0.0:8765"
	}
	if err := saveConfig(cfgPath, cfg); err != nil {
		log.Printf("install: could not write config: %v", err)
	}
	if err := registerTask(); err != nil {
		log.Printf("install: register task failed: %v", err)
	}
	// Другий, незалежний автозапуск — ярлик в автозавантаженні. Якщо задача
	// планувальника не спрацює (а таке буває), агент однаково підніметься при
	// вході користувача. Помилка тут не фатальна: задача лишається основною.
	if err := addStartupShortcut(); err != nil {
		log.Printf("install: startup shortcut failed: %v", err)
	}
	// ТРЕТІЙ шлях. Не надмірність: перші два мають різні точки відмови —
	// планувальник (принципал, політики) і PowerShell (ExecutionPolicy,
	// AppLocker — на цехових ПК цілком реальні). Ключ HKLM\...\Run ставиться
	// через reg.exe, спрацьовує при вході будь-якого користувача і не залежить
	// ні від того, ні від того. Зайвий екземпляр не страшний: порт уже
	// зайнятий, процес тихо вийде на bind.
	if err := addRunKey(); err != nil {
		log.Printf("install: HKLM Run key failed: %v", err)
	}
	if err := openFirewall(portOf(cfg.Bind)); err != nil {
		log.Printf("install: firewall rule failed: %v", err)
	}
	// Старт ЗАРАЗ — прямим спавном процесу, а не `schtasks /run`. На Win10
	// з-під елевейтед-інсталятора `schtasks /run` часто не піднімає сервер у
	// сесії (бойовий випадок 04.09.26 — після інсталятора localhost:8765 усе
	// одно refused, доводилось запускати `-serve` руками). Прямий запуск — те
	// саме, що оператор робив руками, і воно працює завжди. Задача+ярлик
	// лишаються для АВТОЗАПУСКУ ПІСЛЯ РЕБУТУ (onlogon), а не для «зараз», тож
	// конфлікту за порт немає: цей процес живе до перезавантаження, після
	// нього стартує задача.
	startDetachedServe()
	// A copy-paste cheat-sheet for the operator, shown by the installer.
	var b strings.Builder
	b.WriteString("KMill Agent — дані для CRM (Налаштування → Верстати)\r\n\r\n")
	b.WriteString("Токен агента:\r\n  " + cfg.Token + "\r\n\r\n")
	b.WriteString("Порт: " + portOf(cfg.Bind) + "\r\n\r\nАдреса (IP цього ПК):\r\n")
	for _, ip := range localIPv4s() {
		b.WriteString("  " + ip + ":" + portOf(cfg.Bind) + "\r\n")
	}
	b.WriteString("\r\nМеню налаштувань (будь-коли): http://127.0.0.1:8766\r\n")
	_ = os.WriteFile(filepath.Join(exeDir(), "crm-setup.txt"), []byte(b.String()), 0644)
	log.Printf("install done: token set, task+firewall+serve up")
}

// ---------------------------------------------------------------------------
// Windows plumbing (schtasks / netsh / browser). No-ops off Windows so the
// package still builds on the Linux CI host during `go mod tidy`.
// ---------------------------------------------------------------------------

// registerTask реєструє автозапуск при вході через XML, а не рядок команди.
// Причина: рядковий `schtasks /sc onlogon /rl highest` не вміє ні
// restart-on-failure, ні StartWhenAvailable, а елевейтед-onlogon на Win10
// крихкий — після ребуту агент часто не піднімався (бойовий випадок 04.09.26,
// довелось стартувати руками). XML дає:
//   • onlogon БУДЬ-ЯКОГО користувача — через <GroupId>, а не через відсутність
//     <UserId>. Це виміряно, а не припущено (04.09.26): якщо принципал не
//     названо, Windows МОВЧКИ вписує UserId того, хто створював задачу, і
//     тригер входу спрацьовує лише для нього. Інсталятор іде елевейтед, тож
//     власником ставав адмін — а оператор входить під собою, і агент не
//     піднімався ніколи. S-1-5-32-545 = BUILTIN\Users (SID, а не назва: на
//     україномовній Windows група зветься «Користувачі»);
//   • LeastPrivilege: серверу адмін не потрібен (порт 8765 і знімок екрана
//     працюють без прав), а неелевейтед-задача при вході надійніша;
//   • RestartOnFailure — упав, перезапуститься сам за хвилину;
//   • StartWhenAvailable — надолужить, якщо момент входу пропущено;
//   • ExecutionTimeLimit PT0S — сервер живе безкінечно, планувальник його не
//     вбиває за таймером.
func registerTask() error {
	xml := taskXML(exePath())
	tmp := filepath.Join(os.TempDir(), "kmill_agent_task.xml")
	// Task Scheduler чекає UTF-16; кладемо BOM + перекодовуємо.
	if err := os.WriteFile(tmp, utf16WithBOM(xml), 0644); err != nil {
		return fmt.Errorf("write task xml: %w", err)
	}
	defer os.Remove(tmp)
	return runCmd("schtasks", "/create", "/tn", taskName, "/xml", tmp, "/f")
}

func taskXML(exe string) string {
	// <GroupId> замість <UserId>: задача належить групі «Користувачі», тому
	// LogonTrigger спрацьовує на вхід БУДЬ-КОГО і виконується під тим, хто
	// увійшов. Порожній принципал тут не працює — Windows дописує UserId сама
	// (перевірено schtasks /query /xml).
	return `<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
    <!-- СТОРОЖ. Вхід у систему буває раз на добу, а агент може вмерти вдень —
         і тоді верстат лежить до наступного логіну. Реальний випадок 04.09.26:
         агент помер о 20:54, піднявся лише о 21:24 руками, у логу самі старти
         без жодної помилки.
         Раз на ХВИЛИНУ, а не на п'ять (10.09.26): з п'ятихвилинним сторожем
         кожне падіння агента коштувало до п'яти хвилин тиші в CRM — саме такі
         обриви бачили на 150i і 250i. Хвилина — найменший крок планувальника.
         Зайвий старт нічого не коштує: дубль бачить живий /healthz і тихо
         виходить, не пишучи в лог (runServe).
         Чому не RestartOnFailure: він воскрешає ЛИШЕ той процес, який запустив
         сам планувальник. Агента ж могли підняти ярлик, ключ реєстру або
         інсталятор — тоді задача про нього не знає взагалі.
         Повторний запуск нешкідливий: дубль бачить живий /healthz на порту й
         одразу тихо виходить (healthyAgentOn). -->
    <TimeTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <GroupId>S-1-5-32-545</GroupId>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>` + xmlEscape(exe) + `</Command>
      <Arguments>-serve</Arguments>
      <WorkingDirectory>` + xmlEscape(filepath.Dir(exe)) + `</WorkingDirectory>
    </Exec>
  </Actions>
</Task>`
}

func xmlEscape(s string) string {
	r := strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;", `"`, "&quot;")
	return r.Replace(s)
}

// utf16WithBOM кодує рядок у little-endian UTF-16 з BOM — саме цього чекає
// schtasks /xml (інакше «invalid XML»).
func utf16WithBOM(s string) []byte {
	out := []byte{0xFF, 0xFE} // BOM LE
	for _, r := range stdutf16.Encode([]rune(s)) {
		out = append(out, byte(r), byte(r>>8))
	}
	return out
}

// addStartupShortcut кладе ярлик в автозавантаження — ДРУГИЙ, незалежний шлях
// підняти агента при вході. Якщо задача планувальника не спрацює, ярлик усе
// одно стартує сервер у сесії користувача (де тільки й можливий знімок екрана).
//
// Теку беремо СПІЛЬНУ (`AllUsersStartup`, C:\ProgramData\...), а не особисту.
// Та сама пастка, що з принципалом задачі: інсталятор іде елевейтед, і
// `SpecialFolders('Startup')` вертало теку АДМІНА, під яким підтвердили UAC.
// Оператор входить під собою — ярлика в його автозавантаженні немає, і другий
// шлях мовчки не існував. Спільна тека спрацьовує для всіх, хто входить.
//
// Якщо запису в ProgramData немає (агент запущено без прав — «Зберегти» з
// меню налаштувань), відкочуємось на особисту теку: гірше, ніж спільна, але
// краще, ніж нічого.
func addStartupShortcut() error {
	err := writeStartupShortcut("AllUsersStartup")
	if err == nil {
		return nil
	}
	log.Printf("startup shortcut: спільна тека недоступна (%v) — кладу в особисту", err)
	return writeStartupShortcut("Startup")
}

func writeStartupShortcut(folder string) error {
	lnk := `$s=(New-Object -ComObject WScript.Shell);` +
		`$k=$s.CreateShortcut([System.IO.Path]::Combine($s.SpecialFolders('` + folder + `'),'KMillAgent.lnk'));` +
		`$k.TargetPath=` + psQuote(exePath()) + `;` +
		`$k.Arguments='-serve';` +
		`$k.WorkingDirectory=` + psQuote(exeDir()) + `;` +
		`$k.WindowStyle=7;$k.Save()`
	return runCmd("powershell", "-NoProfile", "-NonInteractive", "-Command", lnk)
}

// addRunKey кладе агента в HKLM\Software\Microsoft\Windows\CurrentVersion\Run.
// Найпростіший і найстійкіший автозапуск Windows: спрацьовує при вході будь-
// кого, під тим, хто увійшов (тобто знімок екрана можливий), і ставиться одним
// reg.exe без PowerShell і планувальника.
func addRunKey() error {
	return runCmd("reg", "add",
		`HKLM\Software\Microsoft\Windows\CurrentVersion\Run`,
		"/v", taskName, "/t", "REG_SZ",
		"/d", `"`+exePath()+`" -serve`, "/f")
}

func runKeyPresent() bool {
	out, err := exec.Command("reg", "query",
		`HKLM\Software\Microsoft\Windows\CurrentVersion\Run`, "/v", taskName).CombinedOutput()
	return err == nil && strings.Contains(string(out), taskName)
}

func psQuote(s string) string {
	// Одинарні лапки PowerShell: подвоїти внутрішні одинарні.
	return "'" + strings.ReplaceAll(s, "'", "''") + "'"
}

func restartTask() error {
	_ = runCmd("schtasks", "/end", "/tn", taskName) // ignore "not running"
	return runCmd("schtasks", "/run", "/tn", taskName)
}

// startDetachedServe запускає `kmill-agent.exe -serve` окремим процесом, що
// ПЕРЕЖИВАЄ вихід інсталятора. Не чекаємо на нього (Wait) — інакше -install не
// завершився б. exe зібрано з -H=windowsgui, тож консоль не спливає. Якщо порт
// уже зайнятий (агент якось уже працює), новий процес просто впаде на bind і
// тихо вийде — шкоди нема.
func startDetachedServe() {
	cmd := exec.Command(exePath(), "-serve")
	cmd.Dir = exeDir()
	if err := cmd.Start(); err != nil {
		log.Printf("install: detached serve start failed: %v", err)
		return
	}
	// Не тримаємо дескриптор процесу — хай живе самостійно.
	_ = cmd.Process.Release()
}

// taskState reports whether the scheduled task exists and is currently running.
func taskState() (installed, running bool) {
	out, err := exec.Command("schtasks", "/query", "/tn", taskName, "/fo", "list", "/v").CombinedOutput()
	if err != nil {
		return false, false
	}
	installed = true
	s := strings.ToLower(string(out))
	running = strings.Contains(s, "running") || strings.Contains(s, "виконується")
	return
}

// autostartHealth каже, чи автозапуск справді підніметься після ребуту — а не
// лише «задача існує». Питання не риторичне: задача з <UserId> існує й виглядає
// здоровою, але спрацьовує тільки для одного акаунта, і саме так агент мовчки
// не стартував після перезавантаження (04.09.26). Тому дивимось у ПРИНЦИПАЛ.
//
// Друге поле — ярлик у спільному автозавантаженні: другий, незалежний шлях.
// Обидва порожні = після ребуту агент не підніметься, хоч зараз і працює.
func autostartHealth() (owner string, anyUser bool, shortcut bool, runKey bool) {
	runKey = runKeyPresent()
	out, err := exec.Command("schtasks", "/query", "/tn", taskName, "/xml").CombinedOutput()
	if err == nil {
		// /xml віддає UTF-16; шукаємо по байтах, відкинувши нулі.
		s := strings.Map(func(r rune) rune {
			if r == 0 {
				return -1
			}
			return r
		}, string(out))
		if i := strings.Index(s, "<GroupId>"); i >= 0 {
			if j := strings.Index(s[i:], "</GroupId>"); j > 0 {
				owner, anyUser = strings.TrimSpace(s[i+9:i+j]), true
			}
		} else if i := strings.Index(s, "<UserId>"); i >= 0 {
			if j := strings.Index(s[i:], "</UserId>"); j > 0 {
				owner = strings.TrimSpace(s[i+8 : i+j])
			}
		}
	}
	if dir := os.Getenv("ProgramData"); dir != "" {
		p := filepath.Join(dir, `Microsoft\Windows\Start Menu\Programs\Startup\KMillAgent.lnk`)
		if _, e := os.Stat(p); e == nil {
			shortcut = true
		}
	}
	return
}

func openFirewall(port string) error {
	_ = runCmd("netsh", "advfirewall", "firewall", "delete", "rule", "name="+taskName)
	// profile=any явно: на Win10 мережа часто в профілі «Загальна» (Public), і
	// без цього правило могло не діяти саме там, де верстат (бойовий випадок
	// 04.09.26 — порт довелось відкривати руками).
	return runCmd("netsh", "advfirewall", "firewall", "add", "rule",
		"name="+taskName, "dir=in", "action=allow", "protocol=TCP",
		"localport="+port, "profile=any")
}

func runCmd(name string, args ...string) error {
	out, err := exec.Command(name, args...).CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s: %v: %s", name, err, strings.TrimSpace(string(out)))
	}
	return nil
}

func openBrowser(url string) {
	// `cmd /c start "" <url>` opens the default browser without a console.
	_ = exec.Command("cmd", "/c", "start", "", url).Start()
}

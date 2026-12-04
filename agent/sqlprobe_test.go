package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/microsoft/go-mssqldb/msdsn"
)

func TestRowsAllowedOnlyForToolTables(t *testing.T) {
	for _, name := range []string{"Tools", "ToolPlaces", "MagazinePositions", "SpindleCounters", "ToolLifetime", "Collets"} {
		if !rowsAllowed("dbo", name) {
			t.Errorf("%s: рядки мали бути дозволені", name)
		}
	}
	// Завдання несуть ім'я пацієнта (FirstName/LastName у CommitAddJob), далі — люди
	// англійською й німецькою, навіть коли в назві є «tool»/«maint».
	for _, name := range []string{"Jobs", "JobTools", "Patients", "Users", "ToolUserSettings", "Accounts", "Orders",
		"Settings", "MaintenanceTechnician", "ToolOperatorLog", "SpindleMitarbeiter", "ToolKunde", "ToolAuftrag"} {
		if rowsAllowed("dbo", name) {
			t.Errorf("%s: рядки мали бути заборонені", name)
		}
	}
	// Схема про людей: `Patients.Tools` — не таблиця фрез.
	if rowsAllowed("Patients", "Tools") || rowsAllowed("Customer", "ToolLog") {
		t.Error("схема про людей мала заборонити рядки")
	}
}

func TestPersonalAndSecretColumnsAreHidden(t *testing.T) {
	hidden := []string{"FirstName", "LastName", "MiddleName", "Last_Name", "First Name", "Last-Name", "Surname",
		"Vorname", "Nachname", "UserName", "Username", "Login", "Operator", "OperatorId", "CreatedBy", "Changed_By",
		"PatientId", "Email", "PasswordHash", "Passwort", "Kennwort", "Salt", "ApiToken", "BirthDate", "Geburtsdatum",
		"LicenseKey", "Lizenz", "Telefon", "Adresse", "Strasse"}
	for _, c := range hidden {
		if !columnHidden(c, "nvarchar") {
			t.Errorf("%s мала бути прихована", c)
		}
	}
	// Колонки фрез, що мають лишитись: «Last…» без «Name», назва фрези, довжина, лічильники.
	shown := []string{"Name", "ToolName", "LastChanged", "LastUsed", "OperatingTime", "MaxLifetime", "Length",
		"Slot", "SerialNumber", "Port", "Sort", "Position"}
	for _, c := range shown {
		if columnHidden(c, "int") {
			t.Errorf("%s мала бути видна", c)
		}
	}
	if !columnHidden("Picture", "varbinary") || !columnHidden("RowVer", "timestamp") {
		t.Error("двійкові колонки мали бути приховані")
	}
}

func TestRowsQueryUsesOnlyCheckedColumnsAndNolock(t *testing.T) {
	cols := []sqlColumn{{"Slot", "int"}, {"FirstName", "nvarchar"}, {"Bad]Name", "int"}, {"Run Time", "int"},
		{"Last Name", "nvarchar"}}
	q, shown, hidden := rowsQuery("dbo", "Tools", cols, 5)
	want := "SELECT TOP (5) [Slot], [Run Time] FROM [dbo].[Tools] WITH (NOLOCK)"
	if q != want {
		t.Fatalf("запит:\n got %q\nwant %q", q, want)
	}
	if len(shown) != 2 || shown[0].Name != "Slot" || shown[1].Name != "Run Time" ||
		strings.Join(hidden, ",") != "FirstName,Bad]Name,Last Name" {
		t.Fatalf("shown=%v hidden=%v", shown, hidden)
	}
	if q, _, _ := rowsQuery("dbo", "Tools", []sqlColumn{{"Email", "nvarchar"}}, 5); q != "" {
		t.Fatalf("без жодної дозволеної колонки запиту бути не мало: %q", q)
	}
}

func TestConnectionIsLocalWindowsLoginReadOnly(t *testing.T) {
	for _, part := range []string{"READ UNCOMMITTED", "LOCK_TIMEOUT 1000", "DEADLOCK_PRIORITY LOW"} {
		if !strings.Contains(sqlSetup, part) {
			t.Errorf("сесія без %q", part)
		}
	}
	if strings.Join(sqlProtocols, ",") != "lpc,np" {
		t.Errorf("лише спільна пам'ять і канал на цьому ПК, без TCP: %v", sqlProtocols)
	}
	for _, p := range sqlProtocols {
		dsn := strings.ToLower(sqlDSN(p))
		for _, part := range []string{"protocol=" + p, "authenticator=winsspi", "applicationintent=readonly", "server=localhost"} {
			if !strings.Contains(dsn, part) {
				t.Errorf("%s: DSN без %q: %s", p, part, dsn)
			}
		}
		for _, bad := range []string{"user id", "uid=", "user=", "password", "pwd", "tcp"} {
			if strings.Contains(dsn, bad) {
				t.Errorf("%s: DSN не мусить мати %q: %s", p, bad, dsn)
			}
		}
	}
	// Жодного слова, що змінює дані чи схему, у зашитих запитах.
	write := []string{"INSERT", "UPDATE ", "DELETE", "MERGE", "DROP", "ALTER", "CREATE", "EXEC", "TRUNCATE", "GRANT"}
	for _, q := range []string{sqlSetup, sqlWhoami, sqlTables, sqlColumns} {
		for _, w := range write {
			if strings.Contains(strings.ToUpper(q), w) {
				t.Errorf("запит містить %q: %s", w, q)
			}
		}
	}
}

func TestCellValueHidesFreeTextAndReadsDecimals(t *testing.T) {
	if got := cellValue([]byte{1, 2, 3}, sqlColumn{"Pic", "varbinary"}); got != "<3 байт>" {
		t.Errorf("байти: %v", got)
	}
	// go-mssqldb віддає DECIMAL текстом у []byte — це число, а не «байти».
	if got := cellValue([]byte("36.7516"), sqlColumn{"Length", "decimal"}); got != 36.7516 {
		t.Errorf("decimal: %v", got)
	}
	if got := cellValue([]byte{1}, sqlColumn{"Guid", "uniqueidentifier"}); got != "<id>" {
		t.Errorf("uniqueidentifier: %v", got)
	}
	// Вільний текст із прізвищем латиницею — лише довжина; назва фрези — як є.
	if got := cellValue("Crown Petrenko 36", sqlColumn{"Comment", "nvarchar"}); got != "<текст 17 симв.>" {
		t.Errorf("вільний текст: %v", got)
	}
	if got := cellValue("2.5mm Zr-Al RADIUS", sqlColumn{"Tool_Name", "nvarchar"}); got != "2.5mm Zr-Al RADIUS" {
		t.Errorf("назва фрези: %v", got)
	}
	long := strings.Repeat("я", sqlMaxCell+10)
	if got := cellValue(long, sqlColumn{"Name", "nvarchar"}).(string); !strings.HasSuffix(got, "…") ||
		len([]rune(got)) != sqlMaxCell+1 {
		t.Errorf("обрізання: %d рун", len([]rune(got)))
	}
	when := time.Date(2026, 12, 4, 16, 0, 0, 0, time.UTC)
	if got := cellValue(when, sqlColumn{"Changed", "datetime2"}); got != "2026-12-04T16:00:00Z" {
		t.Errorf("час: %v", got)
	}
	if cellValue(nil, sqlColumn{}) != nil || cellValue(int64(7), sqlColumn{"Slot", "int"}) != int64(7) {
		t.Error("nil і числа — як є")
	}
}

func TestHandlerRejectsBeforeTouchingTheDatabase(t *testing.T) {
	cases := []struct {
		query string
		code  int
	}{
		{"mode=drop", http.StatusBadRequest},
		{"mode=rows&table=Jobs", http.StatusForbidden},
		{"mode=rows&table=Patients", http.StatusForbidden},
		{"mode=rows&schema=Patients&table=Tools", http.StatusForbidden},
		{"mode=columns&table=Tools;DROP", http.StatusBadRequest},
		{"mode=rows&table=Tools&schema=dbo]", http.StatusBadRequest},
		{"mode=rows&table=Tools&limit=0", http.StatusBadRequest},
		{"mode=rows&table=Tools&limit=x", http.StatusBadRequest},
	}
	for _, c := range cases {
		rec := httptest.NewRecorder()
		handleSQLProbe(rec, httptest.NewRequest("GET", "/sqlprobe?"+c.query, nil))
		if rec.Code != c.code {
			t.Errorf("%s: код %d, чекали %d (%s)", c.query, rec.Code, c.code, rec.Body.String())
		}
	}
}

func TestOnlyOneProbeAtATime(t *testing.T) {
	sqlBusy.Lock()
	defer sqlBusy.Unlock()
	rec := httptest.NewRecorder()
	handleSQLProbe(rec, httptest.NewRequest("GET", "/sqlprobe?mode=whoami", nil))
	if rec.Code != http.StatusTooManyRequests {
		t.Fatalf("другий запит мав отримати 429, а не %d", rec.Code)
	}
}

func TestRefusedLoginIsNotRetriedForFiveMinutes(t *testing.T) {
	// Кожна спроба входу — запис у журнал помилок SQL верстата; після відмови
	// агент 5 хв відповідає збереженою помилкою, не підключаючись.
	sqlLoginFailed, sqlLoginError = time.Now().Add(-time.Minute), "mssql: Login failed for user 'SEC\\op'."
	defer func() { sqlLoginFailed, sqlLoginError = time.Time{}, "" }()
	started := time.Now()
	rec := httptest.NewRecorder()
	handleSQLProbe(rec, httptest.NewRequest("GET", "/sqlprobe?mode=tables", nil))
	var out map[string]interface{}
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out["error"].(string), "Login failed") || out["retry_after_s"] == nil {
		t.Fatalf("мала бути збережена відмова: %v", out)
	}
	if time.Since(started) > time.Second {
		t.Fatal("за збереженою відмовою агент не мав підключатись")
	}
	if !isLoginRefused(errString("mssql: login error: Login failed for user 'x'.")) ||
		isLoginRefused(errString("dial timeout")) {
		t.Error("розпізнавання відмови входу")
	}
}

type errString string

func (e errString) Error() string { return string(e) }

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

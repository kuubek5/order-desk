package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestRowsAllowedOnlyForToolTables(t *testing.T) {
	for _, name := range []string{"Tools", "ToolPlaces", "MagazinePositions", "SpindleCounters", "ToolLifetime", "Collets"} {
		if !rowsAllowed("dbo", name) {
			t.Errorf("%s: рядки мали бути дозволені", name)
		}
	}
	// Завдання несуть ім'я пацієнта (FirstName/LastName у CommitAddJob), далі — люди
	// англійською й німецькою, навіть коли в назві є «tool»/«maint».
	for _, name := range []string{"JobTools", "Patients", "Users", "ToolUserSettings", "Accounts", "Orders",
		"MaintenanceTechnician", "ToolOperatorLog", "SpindleMitarbeiter", "ToolKunde", "ToolAuftrag",
		"Customer", "Distributor", "Manufacturer", "ClientAppearance"} {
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
	q, shown, hidden := rowsQuery("dbo", "ToolCounters", cols, 5, 0)
	want := "SELECT [Slot], [Run Time] FROM [dbo].[ToolCounters] WITH (NOLOCK) ORDER BY [Slot] DESC " +
		"OFFSET 0 ROWS FETCH NEXT 5 ROWS ONLY"
	if q != want {
		t.Fatalf("запит:\n got %q\nwant %q", q, want)
	}
	if len(shown) != 2 || shown[0].Name != "Slot" || shown[1].Name != "Run Time" ||
		strings.Join(hidden, ",") != "FirstName,Bad]Name,Last Name" {
		t.Fatalf("shown=%v hidden=%v", shown, hidden)
	}
	if q, _, _ := rowsQuery("dbo", "ToolCounters", []sqlColumn{{"Email", "nvarchar"}}, 5, 0); q != "" {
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
	if got := cellValue([]byte{1, 2, 3}, shownColumn{sqlColumn{"Pic", "varbinary"}, kindLen}); got != "<3 байт>" {
		t.Errorf("байти: %v", got)
	}
	// go-mssqldb віддає DECIMAL текстом у []byte — це число, а не «байти».
	if got := cellValue([]byte("36.7516"), shownColumn{sqlColumn{"Length", "decimal"}, kindLen}); got != 36.7516 {
		t.Errorf("decimal: %v", got)
	}
	if got := cellValue([]byte{1}, shownColumn{sqlColumn{"Guid", "uniqueidentifier"}, kindLen}); got != "<id>" {
		t.Errorf("uniqueidentifier: %v", got)
	}
	// Вільний текст із прізвищем латиницею — лише довжина; назва фрези — як є.
	if got := cellValue("Crown Petrenko 36", shownColumn{sqlColumn{"Comment", "nvarchar"}, kindLen}); got != "<текст 17 симв.>" {
		t.Errorf("вільний текст: %v", got)
	}
	if got := cellValue("2.5mm Zr-Al RADIUS", shownColumn{sqlColumn{"Tool_Name", "nvarchar"}, kindText}); got != "2.5mm Zr-Al RADIUS" {
		t.Errorf("назва фрези: %v", got)
	}
	long := strings.Repeat("я", sqlMaxCell+10)
	if got := cellValue(long, shownColumn{sqlColumn{"Name", "nvarchar"}, kindText}).(string); !strings.HasSuffix(got, "…") ||
		len([]rune(got)) != sqlMaxCell+1 {
		t.Errorf("обрізання: %d рун", len([]rune(got)))
	}
	when := time.Date(2026, 12, 4, 16, 0, 0, 0, time.UTC)
	if got := cellValue(when, shownColumn{sqlColumn{"Changed", "datetime2"}, kindLen}); got != "2026-12-04T16:00:00Z" {
		t.Errorf("час: %v", got)
	}
	if cellValue(nil, shownColumn{}) != nil || cellValue(int64(7), shownColumn{sqlColumn{"Slot", "int"}, kindLen}) != int64(7) {
		t.Error("nil і числа — як є")
	}
}

func TestHandlerRejectsBeforeTouchingTheDatabase(t *testing.T) {
	cases := []struct {
		query string
		code  int
	}{
		{"mode=drop", http.StatusBadRequest},
		{"mode=rows&table=Customer", http.StatusForbidden},
		{"mode=rows&table=Distributor", http.StatusForbidden},
		{"mode=rows&schema=Patients&table=Jobs", http.StatusForbidden},
		{"mode=rows&table=Patients", http.StatusForbidden},
		{"mode=rows&schema=Patients&table=Tools", http.StatusForbidden},
		{"mode=columns&table=Tools;DROP", http.StatusBadRequest},
		{"mode=rows&table=Tools&schema=dbo]", http.StatusBadRequest},
		{"mode=rows&table=Tools&limit=0", http.StatusBadRequest},
		{"mode=rows&table=Tools&limit=x", http.StatusBadRequest},
		{"mode=rows&table=Tools&offset=-1", http.StatusBadRequest},
		{"mode=rows&table=Tools&offset=x", http.StatusBadRequest},
		{"mode=rows&table=Tools&offset=1000001", http.StatusBadRequest},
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

func TestExplicitSpecsOpenShopTablesButNeverPeople(t *testing.T) {
	for _, name := range []string{"Jobs", "JobsArchive", "JobsHistory", "JobInfos", "UserDefinedVariables",
		"Maintenance", "InstrumentsSpindle", "TemperatureSensors", "Settings", "LogicalTools", "Tools", "IOMappings"} {
		if !rowsAllowed("dbo", name) {
			t.Errorf("%s: рядки мали бути дозволені явним переліком", name)
		}
	}
	// Перелік лише для dbo: та сама назва в іншій схемі — звичайні правила.
	if rowsAllowed("Patients", "JobsArchive") || rowsAllowed("staging", "UserDefinedVariables") {
		t.Error("явний перелік не мав діяти поза dbo")
	}
	for _, name := range []string{"Customer", "Distributor", "Manufacturer"} {
		if _, ok := specFor("dbo", name); ok {
			t.Errorf("%s: контакти не мали потрапити в перелік", name)
		}
	}
	// Сторож самого переліку: жодної колонки з іменем людини, контактом, секретом.
	for table, spec := range sqlTableSpecs {
		for col, kind := range spec.cols {
			if columnHidden(col, "nvarchar") {
				t.Errorf("%s.%s: у переліку колонка, яку columnHidden ховає", table, col)
			}
			for _, bad := range []string{"firstname", "middlename", "lastname", "displayname", "patient", "customer"} {
				if col == bad || (bad != "displayname" && strings.Contains(col, bad)) {
					t.Errorf("%s.%s: колонка про людину в переліку", table, col)
				}
			}
			switch kind {
			case kindText, kindISO, kindFile, kindLen:
			default:
				t.Errorf("%s.%s: невідомий вид %q", table, col, kind)
			}
		}
	}
	if _, ok := sqlTableSpecs["jobinfos"].cols["displayname"]; ok {
		t.Error("JobInfos.DisplayName може нести пацієнта — не відкривати")
	}
}

func TestJobInfosQueryDropsPatientColumns(t *testing.T) {
	cols := []sqlColumn{{"Id", "int"}, {"CreationDate", "datetime"}, {"DisplayName", "nvarchar"},
		{"Material", "nvarchar"}, {"Color", "nvarchar"}, {"ToothRange", "nvarchar"}, {"FirstName", "nvarchar"},
		{"MiddleName", "nvarchar"}, {"LastName", "nvarchar"}, {"Tools", "nvarchar"}, {"PatientNote", "nvarchar"}}
	q, shown, hidden := rowsQuery("dbo", "JobInfos", cols, 200, 400)
	want := "SELECT [Id], [CreationDate], [Material], [Color], [ToothRange], [Tools] FROM [dbo].[JobInfos] " +
		"WITH (NOLOCK) ORDER BY [Id] DESC OFFSET 400 ROWS FETCH NEXT 200 ROWS ONLY"
	if q != want {
		t.Fatalf("запит:\n got %q\nwant %q", q, want)
	}
	if len(shown) != 6 || strings.Join(hidden, ",") != "DisplayName,FirstName,MiddleName,LastName,PatientNote" {
		t.Fatalf("shown=%v hidden=%v", shown, hidden)
	}
	for _, c := range shown {
		if c.Kind != kindText {
			t.Errorf("%s: вид %q", c.Name, c.Kind)
		}
	}
}

func TestFileNameShowsOnlyIsoBaseName(t *testing.T) {
	iso := shownColumn{sqlColumn{"FileName", "nvarchar"}, kindISO}
	got := cellValue(`C:\ProgramData\imes-icore\SmartControl\JobTransfer\pmma18_18-proz-x203_2026-12-08_05-10-19.iso`, iso)
	if got != "pmma18_18-proz-x203_2026-12-08_05-10-19.iso" {
		t.Errorf("iso: %v", got)
	}
	// Не .iso (скажімо, STL з прізвищем) — лише довжина, теки не видно.
	if got := cellValue(`D:\cases\Petrenko Ivan\crown.stl`, iso); got != "<текст 32 симв.>" {
		t.Errorf("не iso: %v", got)
	}
	script := shownColumn{sqlColumn{"FileName", "nvarchar"}, kindFile}
	if got := cellValue(`C:/Program Files/imes-icore/Scripts/MeasureTool.cnc`, script); got != "MeasureTool.cnc" {
		t.Errorf("скрипт: %v", got)
	}
	notes := shownColumn{sqlColumn{"Notes", "nvarchar"}, kindLen}
	if got := cellValue("dealer visit, call Mr Smith", notes); got != "<текст 27 симв.>" {
		t.Errorf("примітка: %v", got)
	}
}

func TestRowsQueryOrderKeyAndReadOnly(t *testing.T) {
	// Без Id — ключ із переліку (MigrationId), далі перша видима колонка.
	q, _, _ := rowsQuery("dbo", "__EFMigrationsHistory",
		[]sqlColumn{{"MigrationId", "nvarchar"}, {"ProductVersion", "nvarchar"}}, 10, 0)
	if !strings.Contains(q, "ORDER BY [MigrationId] DESC") {
		t.Errorf("ключ: %s", q)
	}
	// Колонка є в базі, але не в переліку — не читається взагалі.
	q, shown, hidden := rowsQuery("dbo", "Machines", []sqlColumn{{"Id", "int"}, {"CustomerId", "int"},
		{"Notes", "nvarchar"}, {"SecretNewColumn", "int"}}, 10, 0)
	if strings.Contains(q, "CustomerId") || strings.Contains(q, "SecretNewColumn") || len(shown) != 2 ||
		strings.Join(hidden, ",") != "CustomerId,SecretNewColumn" {
		t.Errorf("q=%s shown=%v hidden=%v", q, shown, hidden)
	}
	write := []string{"INSERT", "UPDATE ", "DELETE", "MERGE", "DROP", "ALTER", "CREATE", "EXEC", "TRUNCATE", "GRANT"}
	for _, s := range []string{q, countQuery("dbo", "JobsArchive")} {
		for _, w := range write {
			if strings.Contains(strings.ToUpper(s), w) {
				t.Errorf("запит містить %q: %s", w, s)
			}
		}
		if !strings.Contains(s, "WITH (NOLOCK)") {
			t.Errorf("без NOLOCK: %s", s)
		}
	}
}

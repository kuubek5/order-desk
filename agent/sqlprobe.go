package main

// Розвідка бази SmartControl — ЛИШЕ читання (власник 04.12.26).
//
// Нові CORiTEC (SmartControl) тримають облік фрез (напрацювання, ресурс,
// довжина, поломка) у локальному MS SQL. Сервер SmartControl ходить у базу
// входом Windows (`appsettings.json`: Data Source=localhost;Initial
// Catalog=SmartControl;Integrated Security=True), тож агент під тим самим
// користувачем, найімовірніше, прочитає її так само — без нових логінів і без
// змін на верстаті (заборона власника 20.11.26: системне ПЗ верстатів — лише
// читання). Мережевого підключення теж немає: лише спільна пам'ять (lpc), а
// запасом — іменований канал (np) на цьому ж ПК; TCP не пробуємо.
//
// Захист від запису тримається на тому, що SQL ЗАШИТИЙ тут і він лише SELECT:
// з мережі приходять режим, назва таблиці (звіряється з базою) і кількість
// рядків. `ApplicationIntent=ReadOnly` на звичайному сервері — лише прапор у
// вході, права він не обмежує.
//
// Вплив на SmartControl: READ UNCOMMITTED + NOLOCK (не ставимо спільних
// блокувань і не чекаємо чужих), LOCK_TIMEOUT 1 с, DEADLOCK_PRIORITY LOW,
// таймаут 10 с, один запит одночасно, з'єднання закривається одразу; вхід
// відмовили — 5 хв не пробуємо знову (кожна спроба — запис у журнал SQL).
//
// Пацієнти: у завданнях SmartControl є FirstName/LastName пацієнта. Рядки
// (з 08.12.26) — за ЯВНИМ переліком «таблиця → колонки» (`sqlTableSpecs`):
// історія програм, матеріал/колір/зуби, лічильники, ТО, датчики — так, імена
// пацієнтів і контакти — ні; колонка поза переліком не читається. Таблиця поза
// переліком — лише якщо назва про фрези й не про людей; там ТЕКСТ видно лише в
// колонках із «безпечною» назвою, решта — «<текст N симв.>». Поверх усього
// колонки з іменами, адресами, секретами вирізаються завжди. Шлях програми —
// лише ім'я .iso без тек. Порядок — найновіші першими, сторінки — offset.

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	_ "github.com/microsoft/go-mssqldb"
	_ "github.com/microsoft/go-mssqldb/namedpipe"
	_ "github.com/microsoft/go-mssqldb/sharedmemory"
)

const (
	sqlDatabase      = "SmartControl"
	sqlTimeout       = 10 * time.Second
	sqlMaxRows       = 200
	sqlMaxOffset     = 1_000_000
	sqlDefaultRows   = 20
	sqlMaxCell       = 200
	sqlMaxTables     = 1000
	sqlLoginCooldown = 5 * time.Minute
)

// authenticator=winsspi — лише вхід Windows: без нього драйвер при збої SSPI
// мовчки пробує SQL-логін із порожнім іменем. encrypt=disable: з'єднання
// локальне, пароля немає.
func sqlDSN(protocol string) string {
	return "server=localhost;database=" + sqlDatabase + ";protocol=" + protocol +
		";authenticator=winsspi;app name=KMill-Agent-ReadOnly;ApplicationIntent=ReadOnly" +
		";connection timeout=5;dial timeout=5;encrypt=disable"
}

var sqlProtocols = []string{"lpc", "np"}

var (
	sqlBusy        sync.Mutex
	sqlLoginFailed time.Time // остання відмова входу (під sqlBusy)
	sqlLoginError  string
)

var (
	sqlIdent = regexp.MustCompile(`^[A-Za-z0-9_]{1,128}$`)
	// Колонку з пробілом чи дефісом теж можна назвати, але лише з цими знаками.
	sqlColumnName = regexp.MustCompile(`^[A-Za-z0-9_ \-]{1,128}$`)
	rowTableAllow = regexp.MustCompile(`(?i)(tool|place|magazin|pocket|holder|spindle|maint|counter|runtime|lifetime|wear|collet)`)
	// Таблиці й схеми про людей: англійською й німецькою (виробник — німецький).
	peopleWords = regexp.MustCompile(`(?i)(job|patient|person|customer|client|user|account|login|address|contact|case|order|` +
		`operator|technician|employee|staff|owner|worker|doctor|dentist|member|practice|` +
		`benutzer|bediener|mitarbeiter|kunde|auftrag|konto|praxis|labor|arzt)`)
	// Назва колонки без пробілів, `_` і `-`, малими.
	hiddenColumn = regexp.MustCompile(`^((first|last|middle|given|family|full|sur|vor|nach|user|login|account|display)name|` +
		`(created|changed|modified|updated|edited|deleted)by|operator\w*|user|userid|login)$|` +
		`patient|customer|client|person|email|mail|phone|telefon|mobile|address|adresse|street|strasse|zip|plz|city|` +
		`birth|geburt|password|passwort|kennwort|pwd|secret|token|hash|salt|credential|license|lizenz`)
	// Текст, який можна показати як є: назви полів довідника фрез.
	safeText = regexp.MustCompile(`^(tool)?(name|type|typename|designation|bezeichnung|code|number|nummer|article|articlenumber|` +
		`artikel|artikelnummer|serial|serialnumber|nfc|nfcid|state|status|zustand|unit|material|color|colour|version|` +
		`slot|place|position|pocket|magazine|holder|diameter|shape|category|kind|id|guid)$`)
)

func normColumn(name string) string {
	return strings.ToLower(strings.NewReplacer(" ", "", "_", "", "-", "").Replace(name))
}

// sqlSetup — перше, що йде в сесію: найменший вплив на SmartControl.
const sqlSetup = "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; " +
	"SET LOCK_TIMEOUT 1000; SET DEADLOCK_PRIORITY LOW;"

const sqlWhoami = "SELECT SUSER_SNAME(), DB_NAME(), " +
	"CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)), " +
	"CAST(SERVERPROPERTY('Edition') AS nvarchar(128)), " +
	"IS_MEMBER('db_datareader'), HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'SELECT')"

const sqlTables = "SELECT TOP (1000) s.name, t.name, " +
	"(SELECT SUM(p.rows) FROM sys.partitions p " +
	"WHERE p.object_id = t.object_id AND p.index_id IN (0, 1)) " +
	"FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id " +
	"ORDER BY s.name, t.name"

const sqlColumns = "SELECT c.name, ty.name, c.max_length, c.is_nullable " +
	"FROM sys.columns c JOIN sys.types ty ON ty.user_type_id = c.user_type_id " +
	"WHERE c.object_id = OBJECT_ID(@p1) ORDER BY c.column_id"

type sqlColumn struct {
	Name string `json:"name"`
	Type string `json:"type"`
}

// Як показувати колонку з явного переліку.
const (
	kindText = "text" // текст як є (назва фрези, матеріал, колір, повідомлення верстата)
	kindISO  = "iso"  // шлях програми: лише ім'я файлу і лише .iso, інше — довжина
	kindFile = "file" // шлях системного скрипта (.cnc): лише ім'я файлу
	kindLen  = "len"  // вільний текст: лише довжина
)

// sqlTableSpecs — ЯВНИЙ перелік «таблиця → колонки», чиї рядки агент віддає
// (власник 08.12.26: «розширюй максимально»). Колонка поза переліком не
// читається взагалі, тож нова колонка в новій версії SmartControl (скажімо,
// PatientName) лишиться прихованою сама. `:kind` — як показати текст; без
// нього текст видно як є. Свідомо НЕМАЄ: Customer, Distributor, Manufacturer
// (контакти), а в JobInfos — FirstName/MiddleName/LastName/DisplayName
// (пацієнт), Machines.CustomerId, хеші файлів. Перевірка columnHidden діє й
// поверх переліку — сторож на випадок помилки в ньому.
var sqlTableSpecs = parseTableSpecs(map[string]string{
	"__EFMigrationsHistory": "MigrationId ProductVersion",
	"Assistants":            "Id MachineId Enabled Type Group Application",
	// Velocity/Electricity columnHidden однаково сховав би («city» — адреса).
	"AxisConfiguration": "Id MotionControlId Axis AxisName AxisNumber Type Enabled Offset RefOrder TransRatio " +
		"Direction Acceleration Factor",
	"AxisPosition":          "Id AxisConfigurationId CoordinatesId Position Tag",
	"CommandScripts":        "Id MachineId Command FileName:file ChangeDate FileSize",
	"ProcessScripts":        "Id MachineId Process FileName:file ChangeDate FileSize",
	"SubScripts":            "Id MachineId Name FileName:file ChangeDate FileSize",
	"HardwareManufacturer":  "Id Manufacturer Model Type",
	"HolderMappingContents": "Id HolderMappingId Content",
	"HolderMappings":        "Id MachineId HolderDisplayName HolderType Image Enabled InUse Default",
	"Instruments":           "Id Type MachineId Periphery_Id",
	"InstrumentsSpindle": "Id Instrument_Id ToolPlace_Id MinRotation MaxRotation ActualRotation MinVoltage MaxVoltage " +
		"CleaningCurrentCount CleaningWarnInterval CleaningInterval ReplacementCurrentCount ReplacementInterval " +
		"ReplacementWarnInterval IsAnalog",
	"IOControls":     "Id MachineId Periphery_Id",
	"IOMappings":     "Id IoControlId IoType BitPos ComponentType ContactState Invert SchematicDescription Tag",
	"JobInfoFormats": "Id MachineId Type Description Extension InUse",
	"JobInfos": "Id MachineId CreationDate HolderType Slot SlotDisplayName Material MaterialManufacturer " +
		"MaterialDisplayName MaterialSizeDisplayName Color ColorDisplayName ObjectType ToothRange Tools",
	"Jobs": "Id MachineId RecCreated StartedAt FinishedAt State Reason FileName:iso FileModifiedDate Order Duration " +
		"Iterations Source LoaderPlace JobInfoId",
	"JobsArchive": "Id MachineId RecCreated StartedAt FinishedAt State Reason FileName:iso Duration Iterations Source " +
		"LoaderPlace JobInfoId Order",
	"JobsHistory": "Id MachineId JobArchive_Id StartedAt FinishedAt State Reason FileName:iso UsedTools BrokenTools " +
		"ActualTemp1 ActualTemp2 ActualTemp3 ActualTemp4 ActualTemp5 StateMessage ErrorCode Iterations Source JobInfoId",
	"LengthMeasuringProbes": "Id MachineId CoordinatesId",
	"LogicalTools":          "Id ToolId Name MaterialTypes ServiceLife",
	"Machines": "Id ManufacturerId DistributorId Name Model ModelNumber SerialNumber ManufacturingDate Notes:len " +
		"CadCamId",
	"Maintenance": "Id Machine_Id MachineIntervalInDays MachineMaxRunTime MachineCurrentRunTime CoolantIntervalInDays " +
		"MachineLastMaintenanceAt CoolantLastMaintenanceAt CoolantMaxRunTime CoolantCurrentRunTime",
	"MotionControls":      "Id MachineId SoftwareLimitSwitch_Id Periphery_Id BufferSize MaxAcceleration IsHandlingMotion",
	"MotionVelocity":      "Id NormalLinear NormalRotation FastLinear FastRotation TeachLinear TeachRotation",
	"NodeIdMapping":       "Id NodeId TableName ColumnName StorageType",
	"Periphery":           "Id MachineId HardwareManufacturerId Description SerialNumber Manufacturer Model InUse Type",
	"PredefinedPositions": "Id Machine_Id Name CoordinatesId",
	"Settings":            "Id Machine_Id ArchivingEnabled ArchivingDays ColletButtonVisible DeleteSourceFile HomeDirectory",
	"TemperatureControls": "Id MachineId Periphery_Id",
	"TemperatureSensors": "Id TemperatureControlId CoordinatesId Number Description StopIfOutOfRange StopIfNoSensor " +
		"TempRef TempLowLimit TempHighLimit CoefficientMinTemp CoefficientMaxTemp",
	"ToolChangers":    "Id MachineId ToolChangerTypeId CoordinatesId",
	"ToolChangerType": "Id Type Rows Columns GridMargin ItemMargin",
	"ToolPlaceLayout": "Id ToolChangerTypeId Place Column Row ColumnSpan RowSpan",
	"ToolPlaces":      "Id ToolChangerId CoordinatesId Type State Place",
	"ToolPlaceTools":  "Id ToolId ToolPlace_Id Condition ServiceLife ServiceLifeRemaining LengthCurrent LogicalToolIndex",
	"Tools": "Id LengthMax LengthMin LegacyName Description LengthFree Diameter Classification Image1x Image2x Image3x " +
		"Sku HistoricalSkus Blades Characteristic Coating CustomDisplayName MaterialHeight ToolType",
	"UserDefinedVariables": "Id MachineId RecCreated Name DataType Value Protected",
	"Velocities":           "Id MachineId Process ResourceKey Linear Rotation",
	"VoltageOffset":        "Id Instrument_Id Level Offset",
	"WorkpieceLoaders":     "Id MachineId CoordinatesId SafeDistance",
	"WorkpiecePlaces":      "Id WorkpieceLoaderId CoordinatesId State Place",
	"WorkpieceZeroPoint":   "Id Machine_Id CoordinatesId InUse Name",
}, map[string]string{"__EFMigrationsHistory": "MigrationId"})

// tableSpec: колонки (малими) → як показати, і ключ порядку.
type tableSpec struct {
	cols  map[string]string
	order string
}

func parseTableSpecs(src map[string]string, order map[string]string) map[string]tableSpec {
	out := map[string]tableSpec{}
	for table, list := range src {
		spec := tableSpec{cols: map[string]string{}, order: order[table]}
		for _, item := range strings.Fields(list) {
			name, kind := item, kindText
			if i := strings.IndexByte(item, ':'); i > 0 {
				name, kind = item[:i], item[i+1:]
			}
			spec.cols[strings.ToLower(name)] = kind
		}
		out[strings.ToLower(table)] = spec
	}
	return out
}

// specFor — явний перелік лише для схеми dbo (у SmartControl інших немає).
func specFor(schema, table string) (tableSpec, bool) {
	if !strings.EqualFold(schema, "dbo") {
		return tableSpec{}, false
	}
	spec, ok := sqlTableSpecs[strings.ToLower(table)]
	return spec, ok
}

// rowsAllowed: чи можна показати РЯДКИ таблиці (назви колонок — можна завжди).
// Спершу явний перелік; таблиця поза ним (інша версія SmartControl) — лише
// якщо назва про фрези й не про людей, як до 08.12.26. Схема теж:
// `Patients.Tools` — таблиця не про фрези.
func rowsAllowed(schema, table string) bool {
	if _, ok := specFor(schema, table); ok {
		return true
	}
	return rowTableAllow.MatchString(table) && !peopleWords.MatchString(table) && !peopleWords.MatchString(schema)
}

func columnHidden(name, typ string) bool {
	if hiddenColumn.MatchString(normColumn(name)) {
		return true
	}
	switch strings.ToLower(typ) {
	case "image", "varbinary", "binary", "timestamp", "rowversion", "geography", "geometry", "xml", "sql_variant":
		return true
	}
	return false
}

func isTextType(typ string) bool {
	switch strings.ToLower(typ) {
	case "char", "varchar", "nchar", "nvarchar", "text", "ntext", "sysname":
		return true
	}
	return false
}

// quoteIdent — [назва] із подвоєнням `]`; назва вже звірена з базою й регулярним виразом.
func quoteIdent(name string) string {
	return "[" + strings.ReplaceAll(name, "]", "]]") + "]"
}

// shownColumn — колонка, що йде у відповідь, і як показати її текст.
type shownColumn struct {
	sqlColumn
	Kind string
}

// rowsQuery будує SELECT лише з дозволених колонок, найновіші першими
// (ключ порядку — `Id`, якщо є), зі зсувом для сторінок. Ні значення, ні
// назви з мережі сюди не потрапляють, крім уже звірених із базою; limit і
// offset — цілі, перевірені обробником.
func rowsQuery(schema, table string, cols []sqlColumn, limit, offset int) (string, []shownColumn, []string) {
	spec, explicit := specFor(schema, table)
	shown, hidden := []shownColumn{}, []string{}
	parts := []string{}
	for _, c := range cols {
		kind := kindLen
		if explicit {
			k, listed := spec.cols[strings.ToLower(c.Name)]
			if !listed {
				hidden = append(hidden, c.Name)
				continue
			}
			kind = k
		} else if safeText.MatchString(normColumn(c.Name)) {
			kind = kindText
		}
		if !sqlColumnName.MatchString(c.Name) || columnHidden(c.Name, c.Type) {
			hidden = append(hidden, c.Name)
			continue
		}
		shown = append(shown, shownColumn{c, kind})
		parts = append(parts, quoteIdent(c.Name))
	}
	if len(parts) == 0 {
		return "", shown, hidden
	}
	key := ""
	for _, want := range []string{spec.order, "Id"} {
		for _, c := range shown {
			if want != "" && strings.EqualFold(c.Name, want) {
				key = c.Name
				break
			}
		}
		if key != "" {
			break
		}
	}
	if key == "" {
		key = shown[0].Name
	}
	q := fmt.Sprintf("SELECT %s FROM %s.%s WITH (NOLOCK) ORDER BY %s DESC OFFSET %d ROWS FETCH NEXT %d ROWS ONLY",
		strings.Join(parts, ", "), quoteIdent(schema), quoteIdent(table), quoteIdent(key), offset, limit)
	return q, shown, hidden
}

// countQuery — скільки рядків у таблиці (для сторінок), теж без блокувань.
func countQuery(schema, table string) string {
	return fmt.Sprintf("SELECT COUNT_BIG(*) FROM %s.%s WITH (NOLOCK)", quoteIdent(schema), quoteIdent(table))
}

// baseName — ім'я файлу без тек (і `\`, і `/`).
func baseName(p string) string {
	if i := strings.LastIndexAny(p, `\/`); i >= 0 {
		return p[i+1:]
	}
	return p
}

// cellValue: значення клітинки для JSON з урахуванням типу й виду колонки.
func cellValue(v interface{}, col shownColumn) interface{} {
	typ := strings.ToLower(col.Type)
	switch x := v.(type) {
	case nil:
		return nil
	case []byte:
		switch typ {
		case "decimal", "numeric", "money", "smallmoney":
			// go-mssqldb віддає їх текстом-числом у []byte.
			if f, err := strconv.ParseFloat(string(x), 64); err == nil {
				return f
			}
			return clip(string(x))
		case "uniqueidentifier":
			return "<id>"
		}
		return fmt.Sprintf("<%d байт>", len(x))
	case string:
		if !isTextType(typ) {
			return clip(x)
		}
		switch col.Kind {
		case kindText:
			return clip(x)
		case kindFile:
			return clip(baseName(x))
		case kindISO:
			if name := baseName(x); strings.HasSuffix(strings.ToLower(name), ".iso") {
				return clip(name)
			}
		}
		return fmt.Sprintf("<текст %d симв.>", utf8.RuneCountInString(x))
	case time.Time:
		return x.Format(time.RFC3339)
	case bool, int64, float64, int32, int, float32:
		return x
	default:
		return clip(fmt.Sprint(x))
	}
}

func clip(s string) string {
	if utf8.RuneCountInString(s) <= sqlMaxCell {
		return s
	}
	return string([]rune(s)[:sqlMaxCell]) + "…"
}

func handleSQLProbe(w http.ResponseWriter, r *http.Request) {
	if isPaused() {
		http.Error(w, "спостереження призупинено на верстаті", http.StatusServiceUnavailable)
		return
	}
	if !sqlBusy.TryLock() {
		http.Error(w, "запит до бази вже йде", http.StatusTooManyRequests)
		return
	}
	defer sqlBusy.Unlock()
	q := r.URL.Query()
	mode := q.Get("mode")
	if mode == "" {
		mode = "whoami"
	}
	limit := sqlDefaultRows
	if raw := q.Get("limit"); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 {
			http.Error(w, "limit — ціле від 1", http.StatusBadRequest)
			return
		}
		if n > sqlMaxRows {
			n = sqlMaxRows
		}
		limit = n
	}
	offset := 0
	if raw := q.Get("offset"); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 0 || n > sqlMaxOffset {
			http.Error(w, "offset — ціле від 0", http.StatusBadRequest)
			return
		}
		offset = n
	}
	schema, table := q.Get("schema"), q.Get("table")
	if schema == "" {
		schema = "dbo"
	}
	switch mode {
	case "whoami", "tables", "columns", "rows":
	default:
		http.Error(w, "mode — whoami, tables, columns або rows", http.StatusBadRequest)
		return
	}
	if mode == "columns" || mode == "rows" {
		if !sqlIdent.MatchString(schema) || !sqlIdent.MatchString(table) {
			http.Error(w, "назва таблиці — лише латиниця, цифри й _", http.StatusBadRequest)
			return
		}
	}
	if mode == "rows" && !rowsAllowed(schema, table) {
		http.Error(w, "рядки — лише з таблиць дозволеного переліку й таблиць про фрези (не пацієнти, контакти, користувачі)", http.StatusForbidden)
		return
	}
	started := time.Now()
	if !sqlLoginFailed.IsZero() && started.Sub(sqlLoginFailed) < sqlLoginCooldown {
		writeJSON(w, map[string]interface{}{"mode": mode, "error": sqlLoginError,
			"retry_after_s": int((sqlLoginCooldown - started.Sub(sqlLoginFailed)).Seconds())})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), sqlTimeout)
	defer cancel()
	out, err := runSQLProbe(ctx, mode, schema, table, limit, offset)
	if err != nil {
		if isLoginRefused(err) {
			sqlLoginFailed, sqlLoginError = started, err.Error()
		}
		writeJSON(w, map[string]interface{}{"mode": mode, "error": err.Error(),
			"elapsed_ms": time.Since(started).Milliseconds()})
		return
	}
	sqlLoginFailed = time.Time{}
	out["mode"] = mode
	out["elapsed_ms"] = time.Since(started).Milliseconds()
	writeJSON(w, out)
}

func isLoginRefused(err error) bool {
	low := strings.ToLower(err.Error())
	return strings.Contains(low, "login failed") || strings.Contains(low, "18456") ||
		strings.Contains(low, "cannot open database")
}

var errTableUnknown = errors.New("такої таблиці в базі немає")

// openConn: спільна пам'ять, далі іменований канал — обидва лише на цьому ПК.
func openConn(ctx context.Context) (*sql.DB, *sql.Conn, error) {
	var last error
	for _, protocol := range sqlProtocols {
		db, err := sql.Open("sqlserver", sqlDSN(protocol))
		if err != nil {
			last = err
			continue
		}
		db.SetMaxOpenConns(1)
		conn, err := db.Conn(ctx)
		if err == nil {
			return db, conn, nil
		}
		db.Close()
		last = fmt.Errorf("%s: %w", protocol, err)
		if isLoginRefused(err) || ctx.Err() != nil {
			break // вхід відмовлено чи час вийшов — інший канал не допоможе
		}
	}
	return nil, nil, fmt.Errorf("не підключились: %w", last)
}

func nullableBool(v sql.NullInt64) interface{} {
	if !v.Valid {
		return nil // «не знаю», а не «ні»
	}
	return v.Int64 == 1
}

func runSQLProbe(ctx context.Context, mode, schema, table string, limit, offset int) (map[string]interface{}, error) {
	db, conn, err := openConn(ctx)
	if err != nil {
		return nil, err
	}
	defer db.Close()
	defer conn.Close()
	if _, err := conn.ExecContext(ctx, sqlSetup); err != nil {
		return nil, fmt.Errorf("сесія: %w", err)
	}
	switch mode {
	case "whoami":
		var login, dbName, version, edition sql.NullString
		var reader, canSelect sql.NullInt64
		row := conn.QueryRowContext(ctx, sqlWhoami)
		if err := row.Scan(&login, &dbName, &version, &edition, &reader, &canSelect); err != nil {
			return nil, err
		}
		return map[string]interface{}{"login": login.String, "database": dbName.String,
			"version": version.String, "edition": edition.String,
			"db_datareader": nullableBool(reader), "can_select_database": nullableBool(canSelect)}, nil
	case "tables":
		rows, err := conn.QueryContext(ctx, sqlTables)
		if err != nil {
			return nil, err
		}
		defer rows.Close()
		list := []map[string]interface{}{}
		for rows.Next() && len(list) < sqlMaxTables {
			var s, t string
			var n sql.NullInt64
			if err := rows.Scan(&s, &t, &n); err != nil {
				return nil, err
			}
			list = append(list, map[string]interface{}{"schema": s, "table": t, "rows": n.Int64,
				"rows_allowed": rowsAllowed(s, t)})
		}
		return map[string]interface{}{"tables": list}, rows.Err()
	}
	cols, err := tableColumns(ctx, conn, schema, table)
	if err != nil {
		return nil, err
	}
	if mode == "columns" {
		return map[string]interface{}{"schema": schema, "table": table, "columns": cols,
			"rows_allowed": rowsAllowed(schema, table)}, nil
	}
	query, shown, hidden := rowsQuery(schema, table, cols, limit, offset)
	names := make([]string, len(shown))
	for i, c := range shown {
		names[i] = c.Name
	}
	if query == "" {
		return map[string]interface{}{"schema": schema, "table": table, "columns": names,
			"hidden_columns": hidden, "rows": [][]interface{}{}}, nil
	}
	var total int64
	if err := conn.QueryRowContext(ctx, countQuery(schema, table)).Scan(&total); err != nil {
		return nil, err
	}
	rows, err := conn.QueryContext(ctx, query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	data := [][]interface{}{}
	for rows.Next() {
		vals := make([]interface{}, len(shown))
		ptrs := make([]interface{}, len(shown))
		for i := range vals {
			ptrs[i] = &vals[i]
		}
		if err := rows.Scan(ptrs...); err != nil {
			return nil, err
		}
		line := make([]interface{}, len(vals))
		for i, v := range vals {
			line[i] = cellValue(v, shown[i])
		}
		data = append(data, line)
	}
	out := map[string]interface{}{"schema": schema, "table": table, "columns": names,
		"hidden_columns": hidden, "rows": data, "total": total, "offset": offset, "order": "newest_first"}
	if next := int64(offset + len(data)); next < total && len(data) > 0 {
		out["next_offset"] = next
	}
	return out, rows.Err()
}

// tableColumns — колонки таблиці; заодно доказ, що таблиця справді є в базі.
func tableColumns(ctx context.Context, conn *sql.Conn, schema, table string) ([]sqlColumn, error) {
	rows, err := conn.QueryContext(ctx, sqlColumns, quoteIdent(schema)+"."+quoteIdent(table))
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	cols := []sqlColumn{}
	for rows.Next() {
		var name, typ string
		var size int16
		var nullable bool
		if err := rows.Scan(&name, &typ, &size, &nullable); err != nil {
			return nil, err
		}
		cols = append(cols, sqlColumn{Name: name, Type: typ})
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(cols) == 0 {
		return nil, errTableUnknown
	}
	return cols, nil
}

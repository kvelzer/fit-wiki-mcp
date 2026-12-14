# FIT Wiki MCP

Osobní MCP server pro **studentskou, neoficiální [FIT Wiki](https://fit-wiki.cz/)**. Umí katalog předmětů, strom studijních stránek včetně státnic, navigaci podle sekcí, čtení stránek v Markdownu, diskuse pod stránkami, fulltext, stahování příloh, lokální OCR a předání obrázků modelu klienta pro rukopis a matematiku. Wiki nikdy neupravuje.

## Instalace

Balíček i připnuté závislosti vyžadují **Python 3.11.5 nebo novější**. Z kořene projektu spusť následující příkazy.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
```

Pro čtení PDF, renderování a lokální OCR potřebuješ Poppler a Tesseract s jazykovými daty. Na Ubuntu/Debianu:

```bash
sudo apt-get install poppler-utils tesseract-ocr tesseract-ocr-ces tesseract-ocr-eng
```

Navigace, stránky a hledání fungují i bez systémových OCR nástrojů. Chybějící nástroj vrátí konkrétní `DEPENDENCY_MISSING`.

## Přihlášení a spuštění

Použij samostatný účet **FIT Wiki**. Wiki má vlastní přihlašovací formulář. Univerzitní heslo k portálu Courses do něj nezadávej. Heslo ani cookies neposílej do chatu.

### Systémová klíčenka

V terminálu spusť postupně následující příkazy.

```bash
.venv/bin/fitwiki-mcp login
.venv/bin/fitwiki-mcp status
.venv/bin/fitwiki-mcp --doctor
```

`login` požádá o jméno a skryté heslo. Po úspěšném přihlášení a přečtení chráněného katalogu uloží **skutečné jméno a heslo k wiki** do systémové klíčenky pod službou `fitwiki-mcp`. Každý proces si při prvním čtení vytvoří vlastní relaci. Cookies a CSRF token zůstanou v paměti. Při vypršení relace server provede nejvýše jednu obnovu a jedno opakování čtení.

Na Linuxu je potřeba dostupná služba Secret Service, například GNOME Keyring, ve stejné uživatelské relaci D-Bus pro terminál i MCP klienta. Pro macOS je připravený backend Keychain, který zatím nebyl otestován na zařízení. Přístup dalších procesů téhož uživatele záleží na [nastavení systémové klíčenky](https://keyring.readthedocs.io/en/latest/#security-considerations). Při nedostupné klíčence server heslo automaticky neuloží do souboru.

`status` ukazuje zdroj údajů a existenci záznamu o přihlášení. `--doctor` navíc zkontroluje dostupnost backendu a místních nástrojů. Tyto příkazy neověřují heslo na wiki. Pro stav běžícího procesu použij nástroj `auth_status`. Hodnota `untested` je po startu očekávaná.

Pro lokální odhlášení spusť `.venv/bin/fitwiki-mcp logout`. Příkaz ověří a odstraní z klíčenky uloženou dvojici i při ztrátě nebo poškození obsahu místního souboru s revizí. Stažené materiály i přepisy zůstanou na disku. V případě chyby při mazání odemkni klíčenku a zopakuj `logout`.

Pro koordinaci klientů slouží zámek a náhodná revize v `~/.config/fitwiki-mcp/` nebo `$XDG_CONFIG_HOME/fitwiki-mcp/`. Soubory neobsahují uživatelské jméno, heslo ani cookies. Používej stejný adresář ve všech klientech. Při přihlášení jiného účtu nebo odhlášení přes CLI se změna projeví při dalším volání. Začni znovu bez předchozích kurzorů.

### Prostředí a kompatibilita

Na stroji bez klíčenky můžeš předat dvojici procesu prostřednictvím správce hesel nebo použít soukromý soubor `.env` s oprávněním 0600. Soubor obsahuje heslo v čitelné podobě.

```dotenv
FITWIKI_USERNAME=tvuj_wiki_ucet
FITWIKI_PASSWORD=tvuj_wiki_password
```

Přednost má prostředí procesu, potom `.env` a nakonec klíčenka. V jednom zdroji mají přednost názvy `FITWIKI_*` před staršími aliasy `COURSES_USERNAME` a `COURSES_PASSWORD`. Zkontroluj, že klient nedědí údaje jiného portálu. Jméno a heslo musí být ze stejného zdroje a mít stejnou předponu. Neúplná dvojice je chyba. Prázdná dvojice v prostředí procesu vypne i klíčenku. Hodnoty ze souboru se načítají doslova bez expanze `${...}`.

**Přechod z dřívější verze** funguje bez zásahu, pokud máš kompletní dvojici v prostředí nebo v projektovém `.env`. Pro přechod na klíčenku po úspěšném `login` odstraň přihlašovací proměnné ze staré konfigurace a restartuj příslušné klienty. `logout` nemění prostředí ani `.env`, takže explicitní údaje zůstanou aktivní.

Spusť `.venv/bin/python mcp_server.py` nebo `.venv/bin/fitwiki-mcp` bez argumentů. Server čeká na zprávy přes stdio a diagnostiku posílá na stderr. Launcher i editovatelná instalace najdou projektový `.env` i z jiného pracovního adresáře. Pro instalaci z balíčku nastav `FITWIKI_ENV_FILE` na absolutní cestu. Pokud výslovně zadaný soubor chybí a proces nepředal údaje, server vrátí `CONFIG_ERROR`. Výchozí projektový `.env` může chybět. Server nehledá cizí `.env` v aktuálním pracovním adresáři.

### Přechod z 0.3 na 0.4

Po aktualizaci restartuj server a obnov seznam nástrojů v klientovi. U vlastních integrací uprav volání podle těchto bodů.

- Při každém volání `save_transcription` předej `partial`. Pro výřez nebo neúplný přepis použij `true`, pro celou stranu `false`. Při vynechání pole se nic neuloží.
- Výstupem uložení je potvrzení s `source_hash`, `total_chars`, číslem strany a původem přepisu. Pole `text` bylo odebráno. Kompletní přepis získáš přes `read_attachment` v režimu `auto`. Uložení může vyžadovat přihlášení a stažení originálu pro kontrolu.
- `get_page` vrací nejvýše 50 strukturovaných odkazů najednou. Další načteš pomocí `links_cursor`.
- Dřívější klientské přepisy zůstávají na disku. Po změně parseru se znovu načtou stránky a diskuse. Pro hledání sdílených příloh podle předmětu znovu otevři odkazující stránky a diskuse. Automatické přepisy z PDF a OCR se do hledání znovu zařadí po přečtení příslušných stran novou verzí.

## Klienti

Konfigurační fragment s absolutními cestami pro **Codex, Claude Code, OpenCode v2, pi a Google Antigravity** vygeneruješ takto:

```bash
.venv/bin/python scripts/client_config.py codex
.venv/bin/python scripts/client_config.py claude
.venv/bin/python scripts/client_config.py opencode
.venv/bin/python scripts/client_config.py pi
.venv/bin/python scripts/client_config.py antigravity
```

Generátor jen vypíše konfiguraci; fragment sluč se stávající konfigurací klienta. Hesla se do klientských konfigurací nekopírují.

## Nástroje a workflow

| Nástroj | Použití |
|---|---|
| `auth_status()` | Zdroj údajů, poslední výsledek přihlášení v tomto procesu a další krok bez síťového dotazu |
| `list_courses(query?, cursor?, limit?, refresh?)` | Úplný stránkovaný katalog; vyhledání kódu/názvu, zachování `.21` a jazykových variant |
| `get_namespace_index(namespace?, cursor?, limit?, refresh?)` | Přímé podstránky a podnamespaces ve studijním stromu; výchozí `škola` |
| `get_course_index(course_id, cursor?, limit?, refresh?)` | Hierarchie sekcí a seznam odkazů předmětu |
| `list_pages(course_id, section_id?, cursor?, limit?, refresh?)` | Odkazy vybrané sekce včetně podsekcí, stránek i příloh |
| `get_page(page_id, section?, cursor?, max_chars?, refresh?, links_cursor?)` | Markdown, zdroj a pokračování dlouhé stránky |
| `get_comments(page_id, author?, comment_id?, cursor?, limit?, max_chars?, refresh?)` | Komentáře včetně autora, data, odpovědí, skrytého obsahu a příloh |
| `search(query, course_id?, cursor?, limit?, refresh?)` | Wiki fulltext a již získané přepisy; bez předmětu studijní namespace `škola` |
| `download_attachment(attachment_id, refresh?)` | Originál přílohy v soukromém lokálním úložišti |
| `read_attachment(attachment_id, page?, mode?, max_chars?, cursor?, end_page?)` | PDF (jedna strana či rozsah až 20 stran), obrázek nebo UTF-8 text: přepis, nativní text nebo lokální OCR |
| `get_material_image(attachment_id, page?, region?)` | Skutečný obrazový blok MCP pro model klienta, plus hash originálu |
| `save_transcription(attachment_id, page, text, source_hash, partial, model?)` | Uložení neověřeného přepisu modelu lokálně pro další čtení/hledání |

Začni `list_courses(query="BI-DBS")`, použij vrácené `course_id` v `get_course_index`, vyber sekci a načti stránku či přílohu z vráceného odkazu. Identifikátory předávej přesně, například `škola:předměty:bi-dbs`; neodvozuj URL jen ze zkratky.

Seznamy i dlouhý text vracejí `next_cursor`. Kurzor je vázaný na dotaz, obsah a proces serveru. Po restartu či změně obsahu začni znovu bez něj. U `get_page` má seznam odkazů vlastní stránkování. Celkový počet udává `links_total`. Hodnotu `next_links_cursor` předej jako `links_cursor` pro stejnou stránku. Platí to i pro podstránky a státnicové archivy mimo katalog.

`read_attachment` čísluje strany od 1. Nejdřív dočti text pomocí `next_cursor`, potom pokračuj přes `next_page`. Pro PDF lze zadat rozsah `page..end_page` do 20 stran. V `page_sources` najdeš pro každou stranu metodu, model, varování a příznaky `verified` a `needs_vision`. Rozsah s různými metodami má `method=mixed`.

- `auto` upřednostní existující úplný přepis i u textové přílohy. Jinak čte původní text. Nové OCR zkouší jen při čtení jedné strany.
- `native` čte přímo text PDF nebo soubor UTF-8. Obrázek či prázdná strana mohou vyžadovat vidění.
- `local_ocr` vynutí lokální OCR jediné strany PDF nebo obrázku.

Fulltext přijímá běžná slova a uvozované fráze, nikoliv operátory pro změnu namespace. Vlastní index předmětu se prohledává zvlášť, protože jej wiki namespace filtr nezahrnuje. Výsledek rozlišuje `wiki_fulltext`, `course_index` a `local_transcription`. Pole `metadata.partial` upozorňuje, že OCR index pokrývá jen již zpracované materiály a úplnost cizího wiki indexu nelze zaručit.

### Strom stránek mimo katalog předmětů

`get_namespace_index(namespace="škola")` vrací přímé podnamespaces a stránky. U položky `kind="namespace"` použij `namespace_id` v dalším volání stejného nástroje, u `kind="page"` použij `page_id` v `get_page` nebo `get_comments`. Například `namespace="škola:státnice"` zpřístupní státnicové archivy nezávisle na katalogu předmětů. `namespace="škola:předměty:bi-pst"` projde index stránek PST i tam, kde na ně jeho přehled neodkazuje.

Výsledek obsahuje jen přímé potomky viditelné účtu, podporuje kurzor/refresh a nespouští rekurzivní crawl. Prázdný výsledek vrací `namespace_exists=null`, protože neprokazuje existenci namespace ani absenci skrytých stránek. HTTP operace používá ověřený čtecí POST `call=index`; samotný GET do AJAX endpointu vrací nesprávně kořen stromu.

Externí odkazy, které wiki zabalila jako `fetch.php?media=https…`, se vracejí jako odkazy na skutečný externí cíl i v Markdownu. Nejsou vydávány za interní přílohy a server je nestahuje s wiki přihlašovacími údaji.

### Komentáře a obrázky v diskusi

Diskuse se čte samostatně přes `get_comments`, protože export používaný pro `get_page` ji neobsahuje. Například:

```json
{
  "page_id": "škola:předměty:bi-pst:pst_test_2023-10-11_novak-11-00"
}
```

Autor se filtruje podřetězcem bez ohledu na velikost písmen a diakritiku. `comment_id` vybere konkrétní komentář. Výsledek obsahuje `comment_id`, `parent_id` odpovědi, `author`, `published_at`, Markdown a přímý odkaz na komentář. Neuvedený autor nebo čas jsou `null`. Do textu se zahrne i rozbalovací obsah, ovládání formulářů a přepínače se odstraní.

Přílohy jsou v `attachments` s hotovým `attachment_id` pro `read_attachment` nebo `get_material_image`; samotný seznam komentářů jejich obrazový obsah nepřepisuje. Odkaz komentáře na médium se zaznamená pro předmětové hledání získaných přepisů.

`limit` omezuje počet vrácených částí (1–20, výchozí 10), `max_chars` délku jedné části (100–10 000, výchozí 5000). Dlouhý komentář má opakované ID a pole `part`/`parts`; přes `next_cursor` lze získat celý text. `total` je počet komentářů po filtrování, `page_total` počet všech komentářů stránky a `total_parts` počet částí po rozdělení. Filtr autora nezahrne automaticky odpovědi jiných autorů; jejich vazby zůstávají v `parent_id`.

`discussion_available=false` odlišuje stránku bez dostupné diskuse od dostupné prázdné diskuse. Nerozpoznané nebo poškozené rozložení vrátí `PARSE_ERROR` místo tichého vynechání příspěvků. Cache diskuse platí nejvýše 5 minut, `refresh=true` vynutí nové čtení. Wiki fulltext nepovažuj za úplné hledání v komentářích; k jejich čtení slouží tento nástroj. Publikování komentářů není součástí API.

### OCR a model s viděním

1. Začni s `read_attachment` v režimu `auto`. Pro nové skeny a obrázky používá lokální Tesseract `ces+eng`. U smíšených PDF upozorní na rastrový obsah.
2. Pro rukopis, vzorce, diagramy nebo nejistý výsledek zavolej `get_material_image`. Vrací obrazový blok, ne pouze cestu či base64 v textu.
3. Model **připojeného klienta** přepíše obraz do Markdown/LaTeXu, označí nečitelné části a uloží přepis přes `save_transcription` s vráceným `source_hash`.
4. U výřezu nebo neúplného přepisu nastav `partial=true`, u úplné strany `partial=false`. Částečný přepis nepřepíše celostránkový záznam. Přepisy jsou vždy `verified=false` a originál zůstane dostupný.

`region` je `[left, top, right, bottom]` v rozsahu 0..1. Obraz pro klienta má nejvýše 2000 px na delší straně; pro drobné písmo použij výřez. Lokální render/OCR běží po jedné straně a s omezeným časem, velikostí a souběžností. Nečitelný sken může vrátit `status=needs_vision` místo vymyšleného textu.

Server nevolá samostatné OCR API. Model klienta však může běžet u vzdáleného poskytovatele; tato cesta proto není zárukou lokálního zpracování. Bez modelu s viděním je k dispozici lokální OCR a originál, kvalita rukopisu/matematiky tím není garantovaná.

## Data, cache a limity

Výchozí úložiště je `~/.cache/fitwiki-mcp/<account-hash>/`, mimo repozitář. Adresáře mají oprávnění 0700, soubory 0600; zvolené existující úložiště musí být soukromé. Účet, reprezentace, původní obsah a verze parseru/OCR konfigurace oddělují záznamy. Vazba na přečtené stránky umožňuje předmětové hledání i v přílohách uložených ve společném namespace. Server odmítá cizí URL, jiné wiki akce, nebezpečné lokální cesty a symlinky. Externí odkazy vrací jako odkazy.

Výchozí TTL: katalog/index 24 h, stránky a originály příloh 1 h, hledání 5 min. `refresh=true` vynutí obnovu tam, kde jej nástroj nabízí. První čtení po spuštění nebo změně účtu vyžaduje síť a úspěšné přihlášení i při naplněné cache. Při výpadku sítě v ověřené relaci může server vrátit označenou starší kopii. Při zamítnutí přístupu nebo nenalezení stránky server odstraní její uloženou kopii i diskusi a skryje úryvky ve vyhledávání do dalšího úspěšného načtení zdroje. Čerstvá cache se v rámci TTL nemusí znovu dotazovat na změny oprávnění.

Před použitím originálu server ověří velikost a SHA-256. Pro čtení, vykreslení a kontrolu přepisu používá ověřenou dočasnou kopii. Pokud soubor chybí nebo se změnil, vyžádá nový. Při výpadku sítě vrátí v takovém případě chybu.

Výchozí interval je 1 sekunda mezi HTTP požadavky. Při HTTP 429 server respektuje `Retry-After`. Maximální velikost HTML je 5 MiB a přílohy 50 MiB. Seznam vrací do 50 položek. Samotné pole `markdown` stránky nebo `text` přílohy má nejvýše 30 000 znaků na volání. Ručně ukládaný přepis má limit 100 000 znaků. Delší automaticky získaný text lze celý číst po částech, ale do místního indexu se neuloží. Výsledek na to upozorní v `metadata.partial` a `warnings`. Široké hledání wiki může stáhnout mnoho výsledků najednou; MCP stránkuje získaný seznam lokálně. Místní OCR index má limit 5000 záznamů a pokrývá pouze získané texty.

Volby prostředí a aliasy jsou v [.env.example](.env.example). `FITWIKI_DATA_DIR` nastaví soukromý datový adresář; `FITWIKI_REQUEST_INTERVAL`, `FITWIKI_PAGE_TTL`, `FITWIKI_INDEX_TTL`, `FITWIKI_SEARCH_TTL` a `FITWIKI_OCR_LANGUAGES` upraví chování. Server cookies neukládá a `.env` nepřepisuje.

## Resources

`fitwiki://auth/status` poskytuje stejnou místní diagnostiku jako `auth_status()`.

`fitwiki://courses`, `fitwiki://courses/{course_id}/index`, `fitwiki://pages/{page_id}`, `fitwiki://pages/{page_id}/comments` a `fitwiki://namespaces/{namespace_id}` vracejí JSON ze stejné služby jako nástroje. Dvojtečky v identifikátoru lze zakódovat jako `%3A`. Pro stránkování použij nástroje; základní workflow nezávisí na podpoře resources klientem.

## Ověření a řešení chyb

```bash
.venv/bin/ruff check src tests scripts mcp_server.py
.venv/bin/pytest -q
.venv/bin/python scripts/live_smoke.py --live
.venv/bin/python scripts/live_smoke.py --live --mode legacy
```

Běžné testy jsou offline a používají syntetické fixtures. Live test využije aktivní zdroj údajů a prázdnou dočasnou cache. Kontroluje čerstvost výsledků i následný zásah cache a vypisuje jen technická metadata.

Při `KEYRING_ERROR` zkontroluj dostupnost a odemčení klíčenky. Po `IDENTITY_CHANGED` opakuj požadavek bez kurzoru. Po odmítnutí hesla se server s toutéž konfigurací nepřihlašuje opakovaně. Zopakuj `login` nebo oprav explicitní údaje a restartuj klienta.

Chyby nástroje mají `isError=true` a JSON s `error.code`, `message` a `retryable`. `AUTH_REQUIRED` znamená chybějící údaje/session, `AUTH_FAILED` neúspěšný login, `ACCESS_DENIED` zamítnutý přístup, `NOT_FOUND` chybějící materiál. `INVALID_CURSOR` vyřeš novým požadavkem bez kurzoru; `TOO_LARGE` užším rozsahem; `BUSY` opakováním po skončení jiného renderu. `PROCESS_TIMEOUT` nebo nečitelný lokální OCR řeš menším rozsahem či vision cestou. Stav HTTP 200 server nepovažuje automaticky za úspěšné čtení.

Obsah wiki je neoficiální. U požadavků, klasifikace a aktuálních oznámení ověř oficiální courses portál. Licence a případné výjimky zůstávají vlastností originálních materiálů. Hromadný archiv, generování nových PDF, samostatná OCR služba a sdílené HTTP hostování jsou mimo tuto verzi.

## Licence

Zdrojový kód a dokumentace projektu jsou dostupné pod [licencí MIT](LICENSE), Copyright (c) 2026 kvelzer. Licence projektu se nevztahuje na obsah FIT Wiki ani stažené materiály; ty si zachovávají vlastní licence a podmínky.

<p align="center">
  <img src="docs/logo.png" alt="PortableFix" width="120">
</p>

<h1 align="center">PortableFix</h1>
<p align="center"><i><a href="README.en.md">English version</a></i></p>

<p align="center">
<a href="https://github.com/vxkShelby/portableFixer/actions/workflows/tests.yml"><img src="https://github.com/vxkShelby/portableFixer/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
<a href="https://github.com/vxkShelby/portableFixer/releases/latest"><img src="https://img.shields.io/github/v/release/vxkShelby/portableFixer" alt="Latest release"></a>
<a href="https://github.com/vxkShelby/portableFixer/releases"><img src="https://img.shields.io/github/downloads/vxkShelby/portableFixer/total" alt="Downloads"></a>
<a href="https://github.com/vxkShelby/portableFixer"><img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6" alt="Platform"></a>
</p>

Prenosný diagnostický a opravný nástroj pre Windows 10/11, určený na beh
z USB kľúča. Python 3.12 + PySide6 GUI, akcie vykonáva cez PowerShell.

## Náhľad

![PortableFix screenshot](docs/screenshot.png)

## Rýchly štart

1. Skopíruj celý priečinok na USB kľúč (alebo spusti priamo z disku).
2. Spusti `PortableFix.cmd` (alebo `python main.py` pri vývoji).
3. Bez admin práv beží aplikácia v režime len-diagnostika; tlačidlom
   **Reštartovať ako administrátor** získaš plný prístup.
   Pri prvom spustení sprievodca ponúkne jazyk a zobrazenie (domáci režim
   alebo režim technika) a potom sa na Prehľade otvorí karta s úvodnými
   tipmi. Kartu vrátiš cez ⚙ > **Pomocník – úvodné tipy**.
4. Zaškrtni akcie, over ich v režime **Iba náhľad (DRY-RUN)** (predvolene
   zapnutý), potom hore prepni na **Vykonať zmeny** a spusti naostro.

## Moduly

| Modul | Kategória | Obsah |
|---|---|---|
| M01 | Diagnostika | Systémové informácie (OS, HW, disky, procesy...), triáž pádov (stop kódy, WHEA, história spoľahlivosti, výpisy pádov), rozloženia klávesnice a jazyk systému (prihlasovacia obrazovka, beta UTF-8) |
| M02 | Čistenie | Temp súbory, cache, kôš, Windows Update cache... |
| M03 | Oprava | Disk: SMART, verdikt zdravia diskov, NTFS scan/SpotFix, TRIM, chkdsk pri reštarte |
| M04 | Oprava | Integrita systému: DISM, SFC, AppX, WMI, prehľad aplikácie Xbox a Gaming Services |
| M05 | Oprava | Windows Update: reset služieb a cache, DLL, detekcia, stav Windows 10 ESU (koniec Consumer ESU 12. 10. 2027), triáž kódov chýb inštalácie, prečo sa neponúka nová verzia (safeguard hold, cieľová verzia), zvyšky politík Windows Update (prehľad a vymazanie so zálohou, na spravovanom PC odmietne) |
| M06 | Oprava | Sieť: DNS, hosts, DHCP, Winsock, TCP/IP, zablokovaný prístup hosťa k zdieľaniu SMB (udalosť 31017) |
| M07 | Diagnostika | Autostart: registry Run, Startup, úlohy, služby, WMI, IFEO backdoor, služby bez úvodzoviek, súpis bez položiek Microsoftu (podpis, SHA256) |
| M08 | Zabezpečenie | Defender, firewall, UAC audit + rýchly sken, WPBT disable, prečo nefunguje PIN Windows Hello (len čítanie) |
| M09 | Oprava | Tuning: plán napájania, vizuálne efekty, End Task, Sticky Keys, klasické menu, HAGS, Game DVR (úpravy registra s undo na presný pôvodný stav), Storage Sense (prehľad a mesačné čistenie s presným undo), hry: pripravenosť na anti-cheat (TPM, Secure Boot, VBS), prehľad herných nastavení (Game Mode, HAGS, VRR, obnovovacia frekvencia), vypnutie integrity pamäte (znižuje zabezpečenie, mimo „Vybrať všetko“) |
| M10 | Diagnostika | Drivery: problémové zariadenia (+ reštart), ovládače tretích strán, sieť/GPU, resety grafického ovládača (TDR, udalosť 4101), záloha/obnova |
| M11 | — | Reporting (HTML report po každej dávke, nie katalóg) |
| M12 | Diagnostika | Online: test pripojenia po vrstvách, DNS, proxy |
| M13 | Čistenie | Debloat: telemetria, naplánované úlohy, Fast Startup, reklamy v Exploreri, Recall/Click to Do, história aktivít, poloha, Spotlight, spätná väzba |
| M14 | Oprava | Tlač: tlačiarne, ovládače a ich triedy (WPP), záloha PrintBRM, kompatibilita SMB/NAS, offline/ghost tlačiarne, reset spooleru |
| M15 | Oprava | Zavádzanie/platforma: BCD, TPM, Secure Boot, verdikt pre Secure Boot certifikáty 2023 (termín 19. 10. 2026), pripravenosť WinRE a Quick Machine Recovery, BitLocker, Bezpečný režim, F8 recovery, voľné miesto na systémovom (EFI) oddiele, zapnutie servisnej úlohy Secure Boot, zabránenie automatickému šifrovaniu disku |
| M16 | Oprava | Office: verzia/kanál, licencia a aktivácia (z kódu Product Key najviac posledných 5 znakov), nový vs. klasický Outlook, doplnky Outlooku, OST/PST, rýchla/úplná oprava |
| M17 | Oprava | Prehliadače: rozšírenia, policy, únos domovskej stránky, reset profilu |
| M18 | Oprava | Záloha používateľských priečinkov (Desktop/Documents/Pictures/Favorites), záloha na iný disk so SHA-256 manifestom a overením, obnova zálohy z iného počítača (so sprievodcom), záloha Wi-Fi profilov a OEM kľúča Windows a výpis stavu BitLockera a OneDrive pred preinštalovaním, zapnutie Ochrany systému, súbory, ktoré OneDrive nesynchronizuje (rezervované názvy, dlhé cesty) |
| M19 | Oprava | Voliteľné funkcie Windows: prehľad, .NET 3.5, PowerShell v2, Sandbox |
| M20 | Oprava | Aktualizácia softvéru cez winget: zoznam, zastaraný softvér, update all, Visual C++ a DirectX knižnice (prehľad, inštalácia Visual C++ v14) |
| M21 | Oprava | Hardvérové senzory: PawnIO stav/inštalácia (CPU teplota/hodinky cez LibreHardwareMonitor), opotrebenie batérie (verdikt), test pamäte RAM pri reštarte a jeho výsledok, obmedzovanie výkonu CPU firmvérom (udalosť 37) |
| M22 | Čistenie | Hlbšie čistenie: osamotené uninstall položky, duplicitné súbory, nefunkčné odkazy (.lnk), bezpečné prepísanie voľného miesta |
| M23 | Antivírus | Microsoft Defender: stav, história hrozieb s verdiktom, aktualizácia definícií, rýchly/úplný/offline sken, výnimky, ochrana pred PUA, riadený prístup k priečinkom a pravidlá ASR (prehľad blokovaní s podpisom) |
| M24 | Antivírus | Druhý názor: AdwCleaner, Microsoft Safety Scanner a Kaspersky KVRT - sken bez čistenia, spustený len s overeným podpisom; odstránenie nálezov je samostatná DESTRUCTIVE akcia |
| M25 | Diagnostika | Spánok a zobudenie (len čítanie): čo PC naposledy zobudilo (`powercfg /lastwake`), časovače zobudenia, zariadenia, ktoré smú zobudiť PC, čo bráni uspatiu (`/requests`), stav Modern Standby a správa Sleep Study. Text powercfg sa vypíše tak, ako ho dá Windows; úspech určuje návratový kód |
| M26 | Oprava | Opravné nástroje: dá sa Windows opraviť preinštalovaním na mieste (edícia, zostava, voľné miesto, služby Windows Update, neopravené poškodenie v záznamoch CBS/DISM, postup - nič sa nesťahuje), úplný reset siete (`netcfg -d`, najprv uloží konfiguráciu, treba reštart), obnovenie cache ikon, návod na opravu zavádzania (príkazy `bcdboot`, nikdy sa nespustia automaticky), reset klienta OneDrive (`onedrive.exe /reset`, úplná resynchronizácia; z PortableFix spusteného ako správca len vypíše príkaz) |

## Funkcie pre technika

- **Domáci režim** (⚙ Nastavenia > *Všeobecné* > *Domáci režim – len bezpečné akcie*): zobrazí len
  SAFE akcie, bez odinštalovania programov a bez zákazky. Vypnutím sa vráti
  úplné zobrazenie pre technika.
- **Čo nefunguje?** Pole na Prehľade - napíš, čo klient povedal
  („Outlook sa neotvára“, „nejde internet“, „pomaly sa spúšťa“, SK aj EN,
  s diakritikou aj bez) alebo vlož kód chyby (`0x80073712`) a zobrazia sa 3 najbližšie problémy s riadkom
  *prečo*. **Vybrať diagnostiku** označí SAFE diagnostiky, **Diagnostika +
  opravy** aj nadväzujúce opravy; nič sa nespustí, kým technik nedá
  **Vykonať vybrané** a neschváli v kontrole všetko nad SAFE. Mapa je v
  `Modules/symptoms.yaml` (frázy, synonymá, akcie); nepoznané ID alebo
  diagnostika, ktorá nie je SAFE, sa pri štarte ohlási a preskočí.
- **Predvoľby:** vstavané (Rýchle čistenie, Plná diagnostika, Privacy
  debloat) aj **vlastné** - vyber akcie, klikni **+ Uložiť výber**, pomenuj.
  Vlastné predvoľby sa ukladajú do `Data/settings.json` hneď (nie až pri
  zatvorení), cestujú s USB kľúčom a mažú sa pravým tlačidlom myši.
- **Prehľad (dashboard):** namiesto číselného skóre **stav po oblastiach**
  (Disk, Pády, Bezpečnosť, Aktualizácie, Batéria, Štart systému, Hardvér a
  ovládače): OK / Pozor / Kritické / Nezistené, pod tým dôvody (čo presne
  diagnostika našla) a pri každom probléme tlačidlo **Opraviť: …** (v náhľade
  **Náhľad opravy: …**), ktoré ide cez rovnakú kontrolu ako Vykonať. Verdikty skladajú
  štruktúrované nálezy (`PFJSON:{"findings": [...]}` vo výstupe akcie),
  rozhodnuté podľa hodnôt nezávislých od jazyka Windows (názvy enumov,
  `display.inf`, exit kód bcdedit), nie podľa hľadania textu. Ďalej počty
  odporúčaných opráv podľa kategórií a **história posledných behov na tomto
  PC** s odkazom na report - pri opakovanej návšteve u toho istého klienta
  je hneď vidno, čo sa robilo minule.
- **Výber položiek:** akcia s `items_command` (napr. *Vypnúť vybrané položky
  autoštartu*) najprv vypíše položky a technik v zozname označí, na ktorých
  sa má vykonať (vopred nie je označené nič). Vybrané ID idú príkazu cez
  súbor, nikdy vložením do textu príkazu, a musia prejsť prísnou kontrolou
  formátu; audit zapíše presné ID a `undo.ps1` dostane jeden krok na každú
  zmenenú položku.
- **„Už nastavené“:** akcie s kontrolou stavu (m08, m09, m13) ukážu po
  otvorení kategórie čip *už nastavené / nenastavené*. Ostrý beh akciu, ktorá
  už je nastavená, preskočí a zapíše to do auditu aj reportu; report pri
  ďalšej návšteve uvedie, čo Windows medzitým vrátil, a čo nové pribudlo v
  autoštarte.
- **Bez okna (CLI):** `PortableFix.exe --preset <názov|súbor.json> [--live]
  [--out priečinok] [--accept-risk MODERATE|DESTRUCTIVE] [--job-client X]
  [--language sk|en]` (`--help` vypíše použitie). Exe je okenná aplikácia,
  cmd ani PowerShell naň nečakajú: spúšťaj ho ako
  `start /wait "" PortableFix.exe --preset ...` (potom `%ERRORLEVEL%`) alebo
  `(Start-Process .\PortableFix.exe -ArgumentList '--preset','quick_clean' -Wait -PassThru).ExitCode`.
  Výstup presmerovaný do súboru je v UTF-8. Cesta v úvodzovkách pri
  `--out` nesmie končiť spätným lomítkom: Windows číta `\"` ako
  escapovanú úvodzovku, takže `--out "C:\Moje reporty\"` pohltí
  koncovú úvodzovku - píš `--out "C:\Moje reporty"` (alebo zdvoj posledné
  lomítko). Predvolene DRY-RUN; ostrý beh bez `--accept-risk` pustí len SAFE akcie a
  odmietne sa hneď na začiatku, ak predvoľba obsahuje niečo rizikovejšie
  alebo kontrola pred spustením nájde blokujúci problém. Rovnaký audit,
  bod obnovenia, `undo.ps1` aj report ako z okna; pred prvou DESTRUCTIVE
  akciou sa vždy uloží záloha hive registra (bez okna sa nemá koho spýtať) a
  keď zlyhá, DESTRUCTIVE akcie sa preskočia. `--export-preset <názov>
  <súbor.json>` uloží predvoľbu do súboru; v súbore môže byť aj `"items"`
  (ID položiek pre akcie s výberom položiek). Exit kódy podľa Tronu: 0 OK,
  1 chyba, 2 varovanie (niečo sa preskočilo alebo diagnostika našla
  problém), 3 nepodporovaný Windows,
  4 čaká sa na reštart (ostrý beh odmietla kontrola pred spustením, alebo
  prešla akcia, ktorá ho vyžaduje), 5 spustené z %TEMP%.
- **Pre skripty:** `--list-actions` vypíše všetky akcie (ID, riziko, modul,
  názov), `--symptom "<text alebo kód chyby>"` vypíše to isté, čo pole *Čo
  nefunguje?*: najbližšie problémy, ich diagnostiky a opravy; nič nespustí
  a skončí kódom 2, keď nič nenájde. Oba fungujú aj pri otvorenom okne
  PortableFix (nie počas aktualizácie). `--json` pri ktoromkoľvek príkaze
  vypíše na konci jeden JSON objekt namiesto textu (`exit_code`, `messages`
  a podľa príkazu `actions`, `symptoms` alebo `run_id`, `dry_run`,
  `results`, `findings`, `report`). Okno PortableFix musí byť zatvorené,
  inak príkaz skončí kódom 1 a obyčajným textom.
- **Vlastné akcie (`UserModules/`):** katalógy v `UserModules/<id>/actions.yaml`
  (rovnaký formát ako `Modules/`) sa načítajú vedľa vstavaných, v okne aj v
  reporte majú odznak **vlastná** a aktualizácia ich nemení ani nemaže.
  Nemôžu prepísať vstavaný modul ani akciu s rovnakým ID. `undo_command`
  musí programy mimo Windows volať plnou cestou: `undo.ps1` hľadá programy
  len v priečinkoch Windows a moduly PowerShellu len vo Windows a v Program
  Files, nie v `PATH`. Ako správca ich
  PortableFix načíta len z inštalácie pre všetkých používateľov (Program
  Files), kam môže zapisovať iba správca. Z USB kľúča alebo z inštalácie
  pre jedného používateľa sa ako správca nenačítajú (zapísať ich tam mohol
  ktorýkoľvek program na danom PC) a appka napíše prečo; bez práv správcu
  sa načítajú všade.
- **Podpísaný katalóg:** `Data/SHA256SUMS` (hashe `App/`, `Modules/`,
  `Vendor/`) nesie ed25519 podpis release kľúča (verejný kľúč je zabudovaný
  v `portablefix/signing.py`). Zbalená appka pri štarte overí podpis aj
  hashe a vstavaný modul, ktorého súbory nesedia, **nenačíta** (pri chýbajúcom
  alebo nepodpísanom `SHA256SUMS`, pri `SHA256SUMS` inej verzie, alebo zmene vo `Vendor/` či
  `Modules/symptoms.yaml` žiadny vstavaný modul a ani DLL a fonty z
  `Vendor/`; symlink/junction v týchto priečinkoch alebo súbor, ktorý sa
  nedá prečítať, sa počíta ako zmena). `UserModules/` táto
  kontrola neblokuje. Kto katalóg upravuje zámerne, dá do
  `Data/settings.json` ručne `"allow_modified_modules": true` (varovanie o
  integrite sa zobrazí aj tak; ako správca z USB kľúča alebo z inštalácie
  pre jedného používateľa sa toto nastavenie ignoruje). Spustené zo zdrojákov (`python main.py`) sa
  nič neblokuje.
- **Engine:** akcie bežia cez `App\pfx.exe` (Rust). Ak chcete doterajší
  engine v Pythone, dajte do `Data/settings.json` ručne `"rust_engine": false`.
- **HTML report:** v jazyku aplikácie, so súhrnom zlyhaných akcií (odkazy
  priamo na detail), prehľadom podľa modulov/kategórií, filtrom
  (všetky / len zlyhané / len zmeny) a vyhľadávaním. Tlačidlo **Tlačiť /
  uložiť ako PDF** dá čistý biely výtlačok pre klienta. Report je jeden
  samostatný súbor bez internetu. Sekcia **Bezpečnostný záznam** uvádza
  body obnovenia (bod vytvorený panelom odinštalovania, zvyškov v registri
  alebo winget je označený programami, ktoré chránil - všetkými, ak ich
  bolo vybraných viac - a nevydáva sa za bod obnovenia dávky), zálohu registra, odmietnuté chránené programy
  a pokračovanie napriek bežiacemu programu.
- **Balík pre klienta:** tlačidlo **Uložiť balík pre klienta** (v súhrne
  dávky aj pri každom behu v histórii) uloží jeden ZIP
  `PortableFix_<PC>_<run-id>.zip` s HTML/JSON reportom, audit logom,
  `undo.ps1` (ak existuje) a krátkym README (SK+EN) o tom, ako undo
  bezpečne použiť - pripravené na e-mail alebo archív. Obsahuje len súbory
  toho jedného behu (nikdy `Data/settings.json` ani iné behy).
  Voľba **Pribaliť diagnostiku Windows** (predvolene vypnutá, nastavenie sa
  neukladá) pri uložení spustí vstavané reporty Windows a
  vloží ich do priečinka `diagnostics/`: `msinfo32 /nfo` (bez kategórie Načítané moduly), `systeminfo`
  (CSV), `powercfg /batteryreport` (len notebooky, na desktope sa
  preskočí), `dxdiag /t`, `winget export` (ak je winget), kritické
  udalosti a chyby z denníkov System a Application za 7 dní (`wevtutil
  epl`), `driverquery /v` a `ipconfig /all`. Beží na pozadí s priebehom v
  stavovom riadku, každý report má vlastný časový limit a zlyhaný alebo
  zaseknutý report balík nezhodí - len sa zapíše do
  `diagnostics/README.txt`. Nič sa neanonymizuje: README (SK+EN) opisuje
  každý súbor a upozorňuje, že obsahuje osobné údaje (názov PC, mená
  používateľov, sieťové nastavenia). V režime DRY-RUN sa diagnostika
  zbiera tiež (príkazy len čítajú) a konzola aj README to povedia.
  `powercfg /energy` chýba zámerne - trvá minútu a pridá málo.
- **Okno Zákazka** (**Zákazka…** v hornej lište, Ctrl+J): na karte Zákazka
  je klient / číslo zákazky a poznámka - zobrazia sa v hlavičke reportu spolu
  s menom technika. Meno (zapamätá sa) sa zadáva v ⚙ Nastavenia > *Technik a
  firma*; karta ho ukáže s tlačidlom *Zmeniť v Nastaveniach…*.
- **Redigovať pre klienta** (prepínač v ⚙ Nastavenia > *Technik a firma*,
  predvolene vypnutý, pamätá sa): report (HTML aj JSON) a textové súbory balíka pre klienta
  (`report.html`, `report.json`, kópia `audit_log.jsonl`, README) nahradia
  mená používateľov v cestách (`C:\Users\<user>\`) aj mená profilov
  tohto PC a meno cieľového používateľa (aj `AzureAD\JanNovak`)
  kdekoľvek inde (napr. `PC\Jan Novák`), účet v označenej hodnote
  `DOMÉNA\používateľ` (`Owner : CONTOSO\<user>`), server v UNC ceste
  (`\\<pc>\share`), IPv4/IPv6 (aj v portoch tlačiarní ako `IP_<ip>`) a MAC
  adresy, sériové čísla a ID stroja (BIOS, disky, Service Tag, UUID,
  MachineGuid, IMEI), časti licenčných kľúčov
  (`XXXXX-XXXXX-…`, `PartialProductKey`), názvy Wi-Fi sietí (SSID, aj
  riadok `NetProfile.Name`), AD domény a DNS prípony (`Domain : …`,
  WORKGROUP ostáva), e-mailové adresy, DHCPv6 DUID, heslá a tokeny
  v príkazových riadkoch a URL (`--password`, `/pass:`, `password=`,
  `?token=`, `sig=`, `Bearer …`, `http://user:heslo@`), strojovú časť SID účtov (aj Entra `S-1-12-1-…`) a mená
  lokálnych účtov značkami ako `<ip>` či `<serial>` a názov počítača
  značkou `<pc>`. Údaje zo Zákazky zostanú. Verzie s číslom nad 255 (`10.0.26100.1`) alebo s označením
  (`Version : 2.0.0.0`, stĺpec `DriverVersion` v tabuľke), hashe a GUID
  sa nemenia; loopback, masky a verejné DNS (8.8.8.8, 1.1.1.1) tiež nie.
  Redigovanie je len najlepšou snahou: riadi sa označeniami a tvarom
  hodnôt, preto report pred odovzdaním skontrolujte. Neoznačené krátke štvorčíslie (`ovládač 10.1.18.2`) sa zamení za `<ip>`. Report to na začiatku
  viditeľne uvedie („Redigované pre klienta“) a JSON má `"redacted": true`.
  Táto kópia sa zapíše ako `Reports\pc_<beh>_client.html/.json`; technikov
  `Reports\<počítač>_<beh>.html/.json` ostáva úplný a bez redakcie (číta ho
  história) a nikdy sa nedostane do balíka ani do exportu diagnostiky.
  Redaguje sa až pri zápise kópie pre klienta a pri ukladaní balíka - auditný log
  ani `undo.ps1` na USB sa nikdy nemenia. V kópii `undo.ps1` v balíku sa
  rovnaké údaje skryjú aj v príkazoch, preto je len na čítanie a po spustení
  hneď skončí; zmeny vracajte pôvodným skriptom na USB. Vstavané
  reporty Windows v `diagnostics/` sa neredigujú a `diagnostics/README.txt` to povie. Je to maskovanie podľa
  tvaru hodnoty a anglického názvu vlastnosti (`SerialNumber`, `SSID`),
  nie záruka: hodnota bez takého označenia (napr. v stĺpci tabuľky) môže
  ostať.
- **Prevzatie / odovzdanie** (ďalšie dve karty okna Zákazka, všetko voliteľné):
  karta Prevzatie - nahlásený problém, fyzický stav (text a zaškrtnutie:
  škrabance, prasknutý displej, chýbajúce klávesy, poškodenie tekutinou),
  prevzaté príslušenstvo, záloha dát (klient ju žiada, alebo waiver -
  zálohu odmieta a riziko straty dát berie na seba) a ako sa naložilo s
  heslom (netreba / zadal ho klient / resetované). Pole pre samotné heslo
  neexistuje a nikdy sa nezapisuje. Karta Odovzdanie - Wi-Fi, zvuk,
  kamera, klávesnica, USB, nabíjanie, displej, mikrofón a touchpad / myš: V poriadku / Chyba / N/A,
  komu a kedy sa PC odovzdalo. Každé uloženie so zmenou sa zapíše do
  auditného logu ako `_system` udalosť (`intake`, `outtake`); report
  (HTML aj JSON, v jazyku reportu) ukáže posledné uloženie v sekciách
  „Pri prevzatí“ a „Pri odovzdaní“. Odovzdanie sa zvyčajne vypĺňa až po
  poslednej dávke - uloženie so zmenou preto report tohto behu (a tým aj
  balík na odovzdanie) hneď prepíše; pred prvou dávkou ho zapíše až jej
  koniec. Redigovanie pre klienta sa týka aj
  textu formulárov; meno, komu sa PC odovzdalo, zostane ako údaje zo
  Zákazky.
- **Čas práce:** každá dávka zapíše do auditného logu, ako dlho trvala
  (`batch_duration`), a report uvedie súčet za celý beh (dávky v režime
  DRY-RUN nič neopravujú, preto sa nezapočítajú). Na karte Zákazka
  je aj voliteľný ručný časovač (Spustiť / Zastaviť); jeho štart a stop
  idú do auditného logu behu, takže prežije aj reštart PortableFixu v tom
  istom behu. Report ho ukáže vedľa času dávok (nesčíta ich - časovač
  zvyčajne beží aj počas dávok); bežiaci časovač sa počíta do chvíle
  zápisu reportu. Štart alebo stop po poslednej dávke report prepíše.
- **Branding reportu** (v ⚙ Nastavenia > *Technik a firma*, pamätá sa,
  všetko voliteľné): firma, IČO, kontakt a logo v hlavičke reportu. Logo (PNG
  alebo JPEG, najviac 256 KB) sa overí podľa prvých bajtov súboru, nie
  podľa prípony, a skopíruje sa do `Data/settings.json` ako base64 -
  report ostáva jeden samostatný HTML súbor. Neplatné logo sa odmietne s
  dôvodom a neuloží sa. Redigovanie brandingu nemení.
- **Upozornenie na koniec dávky:** ak je okno v pozadí (napr. počas
  dlhého DISM/SFC), bliká na paneli úloh a zobrazí systémovú notifikáciu
  s počtom OK/zlyhaných akcií.
- **Klávesové skratky:** F5 spustiť, Ctrl+A vybrať akcie na stránke, Ctrl+F hľadať,
  Esc vymazať hľadanie, Ctrl+S uložiť predvoľbu, Ctrl+J okno Zákazka, Ctrl+L prepnúť jazyk,
  F6 / Shift+F6 ďalšia / predošlá časť okna, šípka vpravo v riadku akcie
  náhľad a podrobnosti, F1 prehľad.
- **Odinštalovanie programov a winget aktualizácie:** tieto panely
  rešpektujú DRY-RUN (len vypíšu príkazy), pred akoukoľvek zmenou sa
  opýtajú a každý program, balík aj vymazaný zvyšok v registri (ten sa
  pred vymazaním zálohuje do `%ProgramData%\PortableFix\<run-id>\*.reg`) sa zapíše do
  audit logu. Pred ostrým odinštalovaním, aktualizáciou aj čistením
  zvyškov sa vytvorí bod obnovenia (rovnako ako pri dávke, vrátane
  otázky pri jeho zlyhaní). Kým beží dávka akcií, panely ostré
  odinštalovanie ani aktualizáciu nespustia (dva body obnovenia naraz
  by si prepísali nastavenie limitu), a ak sa počas vytvárania bodu
  zapne DRY-RUN, zmena sa už nevykoná. Ak odinštalovaný alebo aktualizovaný program
  práve beží (podľa cesty k spustenému súboru), panel ho vymenuje a
  požiada o zatvorenie: Retry skontroluje znova, Ignore pokračuje
  (zapíše sa), Cancel nič nezmení.
- **Tichá odinštalácia a dve fronty:** Uninstaller z Uninstall záznamu
  v registri rozpozná typ inštalátora. MSI (`WindowsInstaller=1` alebo
  `MsiExec` v príkaze) sa odinštaluje cez
  `msiexec.exe /x {GUID} /qn /norestart /l*v <log>` (kód produktu sa
  overí prísnym vzorom GUID, `MsiExec /I` sa nikdy nespustí, log je v
  `Logs/<run-id>_msi/`). Inno Setup (`unins000.exe` alebo hodnoty
  „Inno Setup: …“) dostane `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`,
  NSIS (`Uninstall.exe` s hlavičkou NSIS alebo zmienka o NSIS v zázname)
  `/S`. Inak sa použije `QuietUninstallString` od výrobcu a až potom
  interaktívny `UninstallString`. Príkaz sa spustí bez `cmd.exe` a
  argumenty z registra dostane odinštalátor presne tak, ako sú zapísané
  (napr. `-f"…"`, `"…dll",Entry`, `PROP="…"`); systémový program bez
  cesty (`rundll32`, `cmd`) sa vezme zo `System32`, nie z USB kľúča.
  Pre `.exe` teda znaky ako `&` z registra nič nespustia. Príkaz pre
  `.bat`/`.cmd` alebo `cmd`, ktorého argumenty obsahujú `& | < > ^ %`,
  sa nespustí vôbec (cmd.exe by ich vykonal) – taký program treba
  odinštalovať ručne.
  Potvrdenie aj DRY-RUN ukážu, v ktorej fronte je každý program:
  interaktívne bežia najprv, po jednom a bez časového limitu (technik
  ich preklikáva), tiché potom po jednom s limitom 5 minút. Kódy
  msiexec sa vyhodnotia správne: 1605 (produkt už nie je
  nainštalovaný), 1641 a 3010 (odinštalované, treba reštart) sú
  úspech s hlásením (1641 a 3010 aj pri tichom príkaze od výrobcu,
  napr. WiX Burn), pri 1618 (beží iná inštalácia) panel poradí
  skúsiť znova a program nechá v zozname. NSIS odinštalátor sa
  zámerne spúšťa bez `_?=`: skopíruje sa do %TEMP% a dokončí v
  pozadí, preto môže program zo zoznamu zmiznúť až o chvíľu (s `_?=`
  by počkal, ale nechal by po sebe priečinok aj `Uninstall.exe`).
- **Chránené programy:** Uninstaller odmietne odinštalovať ovládače
  grafiky, zvuku a čipovej sady (NVIDIA, AMD, Intel, Realtek), runtime
  WebView2, súčasti Windows (Store, winget, Zabezpečenie Windows) a
  samotný nainštalovaný PortableFix. Riadok ukáže značku „chránené“ s
  dôvodom a nedá sa zaškrtnúť. Zoznam je zámerne krátky: antivírus,
  RMM agent či Visual C++ runtime technik bežne vymieňa, tie chránené
  nie sú. Rozpoznáva sa podľa vydavateľa, názvu produktu a kľúča v
  registri, nie podľa preložených textov.
- **Winget panel nikdy neklame „všetko aktuálne“:** ak winget chýba
  alebo sa nedá spustiť (nie je Inštalátor aplikácií, nie je
  zaregistrovaný pre účet, chýbajú mu závislosti), panel to napíše aj
  s radou, čo robiť. Zlyhaná kontrola ukáže kód chyby winget v hex
  tvare (napr. `0x8A15004B`) a pri poškodených zdrojoch odporučí akciu
  „Reset zdrojov balíkov (winget)“. Zoznam sa číta bez ohľadu na jazyk
  Windows – cez modul Microsoft.WinGet.Client, ak je nainštalovaný,
  inak z tabuľky `winget upgrade` podľa jej štruktúry, nie podľa
  (preložených) nadpisov stĺpcov. Ak sa niektorý riadok tabuľky
  nedá prečítať, panel ukáže zvyšok a upozorní, že zoznam nie je
  úplný. Winget mimo PATH (napr. v zvýšenej
  relácii) sa nájde aj v priečinku WindowsApps.
- **Triáž pádov (M01):** štyri akcie len na čítanie, ktoré treba spustiť
  pred akýmkoľvek čistením. *Triáž pádov* prejde log System za 90 dní
  (BugCheck 1001, Kernel-Power 41, EventLog 6008) a ku každému pádu
  vypíše stop kód s parametrami, cestu k dumpu a zo vstavanej tabuľky
  ~35 najčastejších kódov aj názov a pravdepodobnú príčinu. Súhrn podľa
  stop kódu počíta pády, nie udalosti: udalosti do 10 minút od seba
  (najviac jedna z každého druhu) sú jeden pád. *Hardvérové
  chyby WHEA* zhrnú chyby PCI Express, procesora a pamäte za 30 dní podľa
  súčasti a počtu. *História spoľahlivosti* ukáže index stability 1–10
  s trendom a najčastejšie padajúce programy. *Výpisy pádov ako dôkaz*
  vypíšu Minidump, MEMORY.DMP a LiveKernelReports s veľkosťou a dátumom
  a pri každom súbore povedia, či ho čistenie „Výpisy pádov systému“
  zmaže (maže len predvolené umiestnenia Windows, nie vlastný priečinok
  z CrashControl, a prehľadajú ich vždy) - preto si ich najprv skopírujte. Údaje sa čítajú z event ID, názvov providerov, XML udalostí
  a tried CIM, nikdy z preloženého textu správ, takže fungujú v každom
  jazyku Windows. Triáž pádov a hardvérové chyby WHEA sú aj v predvoľbe
  Plná diagnostika.
- **Prehliadače vo všetkých profiloch (M02, M17):** *Cache prehliadačov*
  čistí všetky profily (Default, Profile N, Guest Profile... - každý
  priečinok v `User Data` so súborom `Preferences`) prehliadačov Chrome,
  Edge, Brave, Vivaldi, Opera a Opera GX (Opera má profil priamo
  v `%APPDATA%\Opera Software\Opera Stable`, ďalšie profily
  v `_side_profiles`, HTTP cache v rovnakej ceste pod `%LOCALAPPDATA%`)
  a všetky profily Firefoxu. Maže len obsah priečinkov `Cache`,
  `Code Cache`, `GPUCache`, `Service Worker\CacheStorage` a `ScriptCache`,
  nikdy cookies, heslá, históriu, záložky ani rozšírenia. Prehliadač,
  ktorý beží, preskočí a vypíše (nikdy ho nezatvára), cez junction ani
  symlink nejde a pri každom profile vypíše uvoľnené MB; DRY-RUN vypíše,
  čo by vyčistil. Rovnaký zoznam profilov používa *Prehľad rozšírení*
  aj *Kontrola domovskej stránky a vyhľadávania* (pribudla URL
  vyhľadávača a stránky pri štarte), takže únos v „Profile 2“ alebo
  v Brave už neujde. *Reset profilu Chrome/Edge* prehliadač už nezatvára:
  ak beží, odmietne pokračovať a nič nezmení - klient by inak prišiel
  o otvorené karty a rozpísané formuláre.
- **Batéria a RAM (M21):** *Opotrebenie batérie* (SAFE) číta
  `powercfg /batteryreport /XML` do dočasného súboru v `%TEMP%`, ktorý
  hneď zmaže. Pre každú batériu vypíše menovitú a plnú kapacitu, zdravie
  v % a počet cyklov. Verdikt: GOOD nad 80 %, CAUTION 60 - 80 %,
  REPLACE pod 60 %. Pri viacerých batériách rozhoduje najhoršia.
  Stolný počítač dostane NO BATTERY a firmvér bez kapacít UNKNOWN;
  plná kapacita 0 pri platnej menovitej často znamená mŕtvu batériu
  a výpis na to upozorní.
  *Naplánovanie testu pamäte RAM pri reštarte* (REQUIRES_REBOOT, nie je
  vo „Vybrať všetko“) robí to isté ako mdsched.exe, ale bez dialógu:
  `bcdedit /bootsequence {memdiag}` nastaví jednorazový štart Windows
  Memory Diagnostic. **PC sa nereštartuje** - reštartuješ ho, keď sa to
  hodí klientovi. Zvyšok dávky na test nečaká. Úspech hlási, len ak
  položka `{memdiag}` existuje, bcdedit skončil s kódom 0 a (ak sa dá
  prečítať hive BCD) jednorazová sekvencia naozaj obsahuje GUID
  `{memdiag}`. Undo zruší test, ktorý ešte nebežal. *Výsledok testu
  pamäte RAM* (SAFE) prečíta posledný výsledok zo systémového denníka
  podľa event ID providera `Microsoft-Windows-MemoryDiagnostics-Results`
  (1101/1201 bez chýb, 1102/1202 chyby, 1103 zrušený, 1104 nedokončený)
  s dátumom a verdiktom PASS / FAIL / INCOMPLETE / NEVER RUN. Nič sa
  nečíta z preloženého textu.
- **Microsoft Defender (M23):** *História hrozieb Defenderu* (SAFE)
  vypíše detekcie za 90 dní (počet aj za 30 dní) - názov hrozby,
  závažnosť, stav, vykonaný zásah, dotknuté súbory, čas - a aktuálny stav
  ochrany (ochrana v reálnom čase, ochrana pred zmenami, vek definícií,
  verzie enginu a produktu, posledný rýchly a úplný sken) s jedným
  riadkom `VERDICT:` (OK / WARNING / ATTENTION / NOT ACTIVE / NOT
  AVAILABLE). *Úplný sken* beží ako úloha na pozadí a každú minútu
  vypíše priebeh; trvá zvyčajne 1 - 3 hodiny a limit akcie je 8 hodín.
  *Offline sken* (REQUIRES_REBOOT, nie je vo „Vybrať všetko“) najprv
  aktualizuje definície, ukáže ID kľúča BitLocker a potom **okamžite
  reštartuje** PC do Microsoft Defender Offline. V dávke beží vždy ako
  posledný, až po zapísaní reportu a `undo.ps1` (pozri *Dávka cez
  reštart*); pred ostrým spustením ulož rozrobenú prácu. *Zapnutie ochrany pred PUA* uloží predošlú
  hodnotu do `%ProgramData%\PortableFix` (priečinok len pre
  administrátorov) a undo ju obnoví. Ak Defender nahradil iný antivírus,
  akcie to zistia z `Get-MpComputerStatus` (AMRunningMode, príznaky
  služby, HRESULT chyby), nikdy podľa preloženého textu: skeny a zmena
  PUA odmietnu bežať s nenulovým kódom a vysvetlením, história hrozieb
  vypíše verdikt NOT ACTIVE - alebo ATTENTION, ak Defender aj tak
  zaznamenal neodstránené či stále aktívne hrozby.
- **Windows 10 ESU (M05):** *Windows 10 ESU - stav a verdikt* (SAFE)
  prečíta stav zápisu do Consumer ESU (`ESUEligibility` a
  `ESUEligibilityResult` v HKCU aj HKLM; čísla mimo verejne známeho
  dekódovania vypíše ako Unknown), vek poslednej kumulatívnej
  aktualizácie zo servisného zásobníka (balíky RollupFix, záloha cez
  históriu Windows Update; viac ako 45 dní = nezáplatované), prítomnosť
  agenta 0patch a build s UBR. Samotný dátum nestačí - reinštalácia, reset
  či opravný upgrade nainštalujú októbrovú aktualizáciu z roku 2025 s
  čerstvým dátumom; build 19045 s UBR najviac 6456 (posledná verejná
  aktualizácia z 14. 10. 2025) preto nikdy nie je PATCHED, lebo žiadna ESU
  aktualizácia neprišla. Riadok `VERDICT:` (OK / ACTION NEEDED /
  PATCHED / UNPATCHED / UNKNOWN / NOT APPLICABLE) nasledujú možnosti:
  upgrade na Windows 11, ESU (Consumer ESU podľa Microsoftu končí
  12. 10. 2027) alebo nové PC. Na Windows 11 oznámi, že ESU sa ho netýka.
- **Storage Sense (M09):** *Storage Sense - prehľad nastavení* (SAFE)
  dekóduje hodnoty `StoragePolicy` v HKCU (zapnuté, kadencia, dočasné
  súbory, kôš, Stiahnuté a počty dní; nezdokumentované hodnoty vypíše ako
  neznáme) aj politiky, ktoré ich prebíjajú. *Storage Sense - zapnúť
  mesačné čistenie* (MODERATE) nastaví mesačný beh, mazanie dočasných
  súborov a súborov v koši starších ako 30 dní, Stiahnuté nechá vypnuté.
  PC tak zostane čisté aj po odchode technika bez akéhokoľvek agenta.
  Presné predošlé hodnoty (typ, hodnotu aj to, či existovali) uloží do
  `%ProgramData%\PortableFix\storage_sense_backup_<SID>.json` a undo ich presne
  obnoví, hodnoty, ktoré predtým neexistovali, zmaže; bez zálohy undo
  odmietne bežať. Opakované zapnutie do 12 hodín - alebo aj neskôr, kým sú
  hodnoty stále tie, ktoré nastavil PortableFix - ponechá prvú zálohu toho istého
  používateľa, takže undo vráti pôvodný stav. **HKCU je hive
  používateľa, pod ktorým PortableFix beží** - obe akcie (aj ESU) vypíšu jeho meno a SID a upozornia, ak je
  prihlásený iný používateľ (technik zvýšil práva vlastným účtom).
- **Tlač (M14):** *Triedy ovládačov tlačiarní a pripravenosť na WPP*
  (SAFE) vypíše pri každom ovládači typ (Type 3 / Type 4), verziu,
  výrobcu, izoláciu a tlačiarne, ktoré ho používajú. Pri každej tlačiarni
  ukáže port (monitor, adresu) a či je pripravená na Windows Protected
  Print, teda či používa inbox IPP class driver (Mopria) alebo Microsoft
  Print To PDF - ovládače od Microsoftu pre konkrétne zariadenia (PCL6
  class driver, Generic / Text Only) pod WPP nefungujú. Riadok
  `VERDICT:` povie, koľko tlačiarní nie je pripravených a koľko z nich
  závisí od ovládačov tretích strán - tie od júla 2027 dostávajú už len
  bezpečnostné opravy. *Záloha
  tlačiarní, ovládačov a portov (PrintBRM)* (MODERATE) uloží všetko
  nástrojom `PrintBrm.exe -B` do
  `%ProgramData%\PortableFix\printer_backups\<dátum_čas>.printerExport`
  (priečinok len pre administrátorov) a vypíše príkaz na obnovu
  `PrintBrm.exe -R -F <súbor>`. Automatické undo nemá - obnovu spustí
  technik sám. Spustite ju pred odstránením ovládačov alebo resetom
  tlačového systému. *Kompatibilita SMB a zdieľanej tlače* (SAFE) pri
  nefunkčnom starom NAS alebo zdieľanej tlačiarni vypíše SMB1 (klient
  aj server), povinné podpisovanie, prihlásenie hosťa, ochranu
  tlačového RPC (`RpcAuthnLevelPrivacyEnabled`, RPC politiky) a
  inštaláciu ovládačov z tlačových serverov. Ku každému vysvetlí, čo
  staré zariadenie potrebuje, a verdikt SECURE / WEAKENED povie, či je
  niektorá ochrana oslabená (WEAK DEFAULT: nikto nič neoslabil, ale
  predvolené prihlásenie hosťa pred Windows 11 24H2 je slabšie, než sa
  odporúča). Nič nemení a bezpečnosť nikdy neznižuje.
  Keď Zaraďovač tlače nebeží, prehľad ovládačov aj záloha skončia s
  chybou a vysvetlením a SMB prehľad to uvedie. Všetko sa číta z
  cmdletov, registrov a kódov, nikdy z preloženého textu.
- **Záloha dát klienta na iný disk (M18):** *Záloha dát používateľa na
  iný disk* (MODERATE, nie je vo „Vybrať všetko“) kopíruje Desktop,
  Documents, Pictures, Downloads a Favorites aktuálneho používateľa
  (aj presmerované do OneDrive) a záložky Chrome, Edge, Brave a Firefox
  na disk, z ktorého beží PortableFix, do
  `PortableFix_Backups\<POČÍTAČ>_<čas>\Files`. Cieľ sa neberie
  z dialógu: je to disk aktuálneho priečinka procesu, ktorý zabalená appka pri
  štarte nastaví na svoj koreň - preto PortableFix spúšťajte z externého
  disku. Akcia odmietne systémový disk, inú partíciu toho istého
  fyzického disku, cestu bez písmena disku a disk bez dostatku voľného
  miesta (odhad + 256 MB). Kopíruje `robocopy /E /COPY:DAT /R:1 /W:1
  /XJ /XA:O` (nikdy nevojde do junction, nesťahuje súbory OneDrive,
  ktoré sú len online), exit kód 0 - 7 berie ako úspech, 8+ ako chybu.
  Potom zapíše `manifest-sha256.csv` (relatívna cesta, veľkosť,
  SHA-256), SHA-256 manifestu vypíše do reportu a výsledok behu uloží
  do `backup-status.txt`; ak je v manifeste menej súborov ako v odhade,
  vypíše WARN (robocopy mohol potichu vynechať priečinok). Na zdroji nič
  nemaže. Zálohuje sa profil
  účtu, pod ktorým appka beží. *Overenie zálohy na inom disku* (SAFE)
  znova zahashuje najnovšiu zálohu tohto PC a vypíše chýbajúce,
  zmenené a nečitateľné súbory s verdiktom OK / FAIL; bez zálohy
  (NO BACKUP) tiež skončí chybou. *Zoznam
  existujúcich záloh* ukáže aj zálohy na disku PortableFix. Záloha nie
  je šifrovaná a súbor nad 4 GB sa na FAT32 nezmestí (záloha skončí
  ako INCOMPLETE). Kontrola toho istého fyzického disku nerozpozná
  písmeno SUBST ani pripojený VHD(X) uložený na systémovom disku.
- **Autoštart bez položiek Microsoftu** (M07, SAFE): jeden súpis
  všetkých miest autoštartu - Run/RunOnce, Startup, naplánované úlohy,
  služby a ovládače (pri svchost aj ServiceDll), Winlogon, AppInit_DLLs,
  balíčky LSA, monitory tlače, Winsock, BootExecute, IFEO a Active Setup.
  Pri každej položke nájde skutočný súbor (úvodzovky, argumenty,
  `rundll32 x.dll,Vstup`, `%premenné%`, cesty k System32), zistí podpis
  Authenticode s podpisovateľom, SHA256 a čas zmeny. Položky podpísané
  Microsoftom skryje (podpis musí byť platný a certifikát aj jeho vydavateľ
  Microsoftu, alebo `IsOSBinary`); IFEO presmerovania, skriptovacích
  hostiteľov a spúšťače (powershell.exe, cmd.exe, wscript.exe, conhost.exe...)
  a ovládače tretích strán podpísané cez WHQL ukáže vždy; rundll32,
  regsvr32, msiexec a podobných hostiteľov vtedy, keď argumenty ukazujú
  na súbor mimo priečinka Windows alebo na sieť (poznámka uvedie súbor a
  jeho podpis). Pri 32-bitových AppInit_DLLs a Winsock hľadá súbor v
  SysWOW64. Ostatné
  vypíše so stabilným ID `AR-xxxxxxxxxxxx` (hash miesta, názvu a príkazu),
  najprv s neplatným podpisom a nepodpísané, potom chýbajúce súbory, s
  počtami podľa kategórie a riadkom `SUMMARY`. Podpis sa overuje raz na
  súbor, súbory nad 200 MB sa nehašujú. Nepodpísaný súbor v priečinku
  Windows môže byť podpísaný katalógom, ak nebeží služba CryptSvc - pri
  položke je poznámka. Nič nemení. Vypínanie robí akcia **Vypnúť vybrané
  položky autoštartu (vratne)**: Run hodnoty presunie do kľúča
  `PortableFix\AutorunsDisabled`, naplánované úlohy mimo `\Microsoft\` vypne
  a služby tretích strán prepne na Zakázané (s uložením pôvodného typu
  štartu, vrátane oneskoreného) - každú s presnou inverziou v `undo.ps1`.

## Bezpečnostné mechanizmy

- **Profil prihláseného používateľa:** keď technik zvýši práva vlastným
  admin účtom (klient zostane prihlásený), PortableFix beží pod iným
  účtom, než má pracovnú plochu. Pri štarte porovná SID vlastníka
  `explorer.exe` vo vlastnej relácii (cez RDP je to RDP relácia, nie
  konzola; bez explorera rozhodne používateľ relácie podľa WTS) so SID
  svojho procesu. Ak sa líšia, pod hornou lištou ukáže pásik „Nastavenia
  používateľa pôjdu do profilu <používateľ> (prihlásený), nie do profilu
  technika“. Každá akcia dostane premenné `$__pfUserHive`
  (`Registry::HKEY_USERS\<SID>`, pri zhode je to hive vlastného účtu) a
  `$__pfUserSid`. Akcie M13, ktoré menia nastavenia používateľa (návrhy
  v Štarte, webové výsledky, Copilot, reklamné ID, reklamy v
  Prieskumníkovi, blokovanie reinštalácie, Recall), zapisujú do tohto
  hive a akcie autoštartu M07 z neho čítajú (Run, Winlogon, priečinok
  Startup používateľa) a vypínajú; rovnako reset proxy v M12 a jeho
  kontrola, M08 *obnova Task Managera a Regeditu*, akcie M16 pre doplnky
  a profil Outlooku, akcie prehliadačov M17 a M09 *Storage Sense*;
  spustené samostatne mimo PortableFixu použijú `HKCU:`. Akcie M02 pre
  cache a dočasné súbory používateľa (dočasné súbory, cache prehliadačov
  a aplikácií tretích strán, cache shaderov, cache náhľadov) odmietnu
  bežať, keď sa prihlásený používateľ líši od zvýšeného účtu - vyčistili
  by len cache technika a nahlásili úspech; čistenie hlásení WER vtedy
  vyčistí len hlásenia za celý systém. Ak je
  používateľ medzitým odhlásený (hive nie je načítaný), akcia nič
  nezmení, vypíše „Profile hive not loaded, skipped“ a skončí s chybou
  (hive sa nikdy nenačítava cez `reg load`). Cieľový používateľ a SID sú
  v audit logu pri každej akcii aj udalosti, v hlavičke reportu pri
  údajoch o zákazke a `undo.ps1` vráti zmenu v tom istom profile. Keď sa
  prihláseného používateľa nedá jednoznačne určiť (explorer pod viacerými
  účtami), pásik na to upozorní a nastavenia idú do vlastného profilu.
- **Úrovne rizika:** každá akcia je označená SAFE / MODERATE /
  DESTRUCTIVE / REQUIRES_REBOOT. MODERATE a vyššie vyžadujú potvrdenie,
  DESTRUCTIVE má osobitné varovanie o nevratnosti.
- **Kontrola pred spustením:** ostrá dávka s akciou MODERATE alebo vyššou
  ukáže jednu obrazovku namiesto otázky pri každej akcii. Vidno na nej
  všetky vybrané akcie s úrovňou rizika a textom varovania, či vznikne
  bod obnovenia, čo sa nedá vrátiť a čo vyžaduje reštart. Každú
  DESTRUCTIVE akciu treba osobitne odškrtnúť („Rozumiem, je to
  nevratné“), inak sa nespustí. Jedno potvrdenie pokryje celú dávku a
  audit log pri každej akcii zapíše presný text, ktorý technik potvrdil
  (alebo odmietol).
- **Dávka cez reštart:** akcia, ktorá PC reštartuje okamžite
  (`restarts_pc: true` v `actions.yaml`, dnes *Offline sken* Defendera),
  beží v dávke vždy posledná. Pred ňou sa zapíše audit log (udalosť
  `restart_pending`), `undo.ps1` aj HTML report, takže záznam ostane,
  aj keď sa PC hneď reštartuje; ak sa niečo z toho zapísať nedá,
  akcia sa nespustí. Akcia, ktorej zmenu dokončí až reštart
  a ďalšie akcie by bežali proti rozpracovanému stavu
  (`restart_before_next: true`: *Plná kontrola disku pri reštarte* a
  *Odinštalovanie poslednej aktualizácie*), po úspechu dávku zastaví.
  *Plná kontrola disku pri reštarte* hlási úspech, len ak je kontrola
  naozaj naplánovaná (dirty bit zväzku alebo záznam `autochk` pre disk
  v `BootExecute`), inak zlyhá a dávka pokračuje bez reštartu.
  Zvyšok dávky (id akcií, run_id, DRY-RUN, údaje o zákazke, kroky
  `undo.ps1`) sa uloží do `Data/pending_batch.json` a PortableFix
  povie, že treba reštartovať. Kroky `undo.ps1` z ďalších dávok v tom
  istom okne pred reštartom sa do súboru dopisujú, aby o ne pokračovanie
  neprišlo; zálohy registrov sa ukladajú relatívne k priečinku
  PortableFix, takže ich nájde aj pri inom písmene USB (chýbajúcu
  zálohu ohlási). Akcie s výberom položiek si pamätajú, čo sa vybralo pred
  reštartom, a zoznam sa znova neukáže (položky, ktoré medzitým zmizli, sa
  vynechajú). Ak sa pri pokračovaní prepne DRY-RUN na režim prvej
  časti dávky, kontrolná obrazovka to povie. Pri ďalšom spustení PortableFix ponúkne
  pokračovanie: súhlas označí zvyšné akcie a znova otvorí kontrolnú
  obrazovku (aj pri dávke len zo SAFE akcií), odmietnutie uloženú dávku
  zahodí. Pokračovanie používa rovnaký run_id, takže audit log, report
  aj `undo.ps1` sú pre celú zákazku jedny. Súbor starší ako 24 hodín
  alebo z iného počítača sa zmaže bez otázky. PortableFix nič
  neregistruje na automatické spustenie s Windows - po reštarte ho
  technik spustí sám. Kontrolná obrazovka vopred vypíše, ktorá akcia
  pobeží posledná a ktoré akcie počkajú na reštart. Bezpečnostný záznam
  reportu to uvedie v jazyku reportu a s názvami akcií: reštart a čo sa
  uložilo na pokračovanie (alebo že sa uložiť nepodarilo), pokračovanie
  po reštarte, akcie vynechané pre chýbajúci katalóg, odmietnuté
  pokračovanie a chýbajúcu zálohu registra z prvej časti.
- **PC neuspí počas dávky:** kým beží dávka (vrátane zápisu reportu),
  PortableFix cez `SetThreadExecutionState` bráni uspaniu systému
  (obrazovka sa môže vypnúť). Po dávke alebo pri zatvorení okna sa
  nastavenie hneď vráti.
- **Pre-flight kontrola:** pred ostrou dávkou, ktorá mení systém, sa
  overí stav PC. **Blokuje:** iná úloha PortableFix práve mení systém
  (winget, odinštalovanie, aktualizácia), chýbajúce admin práva pre
  akcie meniace systém, čakajúci reštart Windows Update alebo
  servisovania súčastí pred opravami, menej ako 5 GB voľného miesta na
  systémovom disku a batéria pod 30 % pri dlhých akciách alebo akciách
  s reštartom. **Upozorní:** beh na batériu, menej ako 10 GB voľného
  miesta, čakajúce premenovanie súborov. Blokovanie (okrem inej bežiacej
  úlohy) sa dá vedome obísť zaškrtnutím, obídenie sa zapíše do audit
  logu a reportu.
- **Najprv image - brána zdravia disku:** akcie, ktoré disk silno
  zaťažia, majú v `actions.yaml` pole `stresses_disk: true` (M03: plná
  kontrola `chkdsk /f /r` pri reštarte, optimalizácia
  TRIM/defragmentácia, online oprava SpotFix; M22: bezpečné prepísanie
  voľného miesta `cipher /w`). Keď je taká akcia v ostrej dávke,
  pre-flight raz, pri otvorení kontrolnej obrazovky, spustí rovnaký
  skript ako SAFE akcia **Zdravie diskov - verdikt** (jedno spustenie
  PowerShellu s limitom 20 s, na pozadí - okno počas neho reaguje a
  tlačidlo „Zrušiť dávku“ dávku zruší a zapíše to do audit logu). Ak systémový disk hlási FAILING alebo
  WARNING, zobrazí sa blokovanie „najprv zálohujte alebo vytvorte image
  disku“, ktoré sa dá obísť len vedomým zaškrtnutím a obídenie sa zapíše
  do audit logu. Keď systémový disk nevieme určiť, rozhoduje najhorší
  disk. UNKNOWN (VM, USB adaptér, chýbajúce práva) ani zlyhanie sondy
  nikdy neblokujú. SFC a DISM príznak nemajú: čítajú len súbory Windows
  (niekoľko GB, podobne ako bežná aktualizácia) a blokovanie by
  zastavilo väčšinu opráv aj na opotrebovanom, no funkčnom SSD.
- **Zdravie diskov - verdikt (M03, SAFE):** pre každý fyzický disk
  vypíše `Get-PhysicalDisk` (HealthStatus, OperationalStatus,
  MediaType, BusType), `Get-StorageReliabilityCounter` (opotrebovanie,
  teplota, neopravené chyby čítania, hodiny prevádzky, ak sú
  čitateľné) a SMART predpoveď zlyhania z `root\wmi`
  `MSStorageDriver_FailurePredictStatus`. Na konci je pre každý disk
  jeden riadok `VERDICT:` so stavom OK, WARNING, FAILING alebo UNKNOWN
  a kódmi pravidiel, ktoré rozhodli. **FAILING:** HealthStatus
  Unhealthy, OperationalStatus Predictive Failure / Error /
  Non-Recoverable Error alebo PredictFailure. **WARNING:** HealthStatus
  Warning, stav Degraded / Stressed, neopravené chyby čítania alebo
  opotrebovanie od 90 %. Rozhodujú len číselné hodnoty a názvy enumov
  CIM, nikdy lokalizovaný text.
- **DRY-RUN:** predvolene zapnutý — akcie sa len vypíšu (alebo spustia
  read-only náhľad), nič sa nemení. Preto sa v DRY-RUN nič nepotvrdzuje
  a bod obnovenia sa nerobí; súhrn vypíše, čo bude treba potvrdiť pred
  vykonaním zmien. Na inom počítači ako naposledy sa aplikácia vždy
  spustí v režime Iba náhľad.
- **Bod obnovenia:** raz za dávku, pred prvou akciou, ktorá **mení
  systém**, sa vytvorí System Restore Point na systémovom disku
  (best-effort; pri zlyhaní sa aplikácia opýta, či pokračovať).
  Rozhoduje účinok akcie, nie kategória modulu: DESTRUCTIVE vždy;
  inak pole `changes_system: true/false` v `actions.yaml`, ak ho akcia
  má; inak MODERATE / REQUIRES_REBOOT áno a SAFE nie. Čisto
  diagnostické kontroly tak bod obnovenia nikdy nespustia a debloat
  z M13 (MODERATE zmeny registra, odstránenie OneDrive) ho už má.
  `changes_system: false` majú akcie, ktorých účinok bod obnovenia
  nevie vrátiť (Kôš, cache prehliadačov a písiem, výpisy pádov,
  prepis voľného miesta, aktualizácia a sken Defendera), SAFE akcia,
  ktorá mení stav systému, musí mať `changes_system: true` (stráži to
  test katalógu). Windowsový 24-hodinový limit na vytváranie bodov
  obnovenia sa na tento jeden bod dočasne zruší a pôvodné nastavenie
  sa hneď obnoví - predtým Windows bod potichu preskočil a dávka
  bežala bez neho. Dávka len zo SAFE akcií, ktoré systém nemenia,
  nemá bod obnovenia ani pre-flight kontrolu, a preto môže bežať aj
  popri odinštalovaní či winget aktualizácii.
- **Úplná záloha registra (voliteľná):** pri dávke s DESTRUCTIVE
  akciou ponúkne kontrolná obrazovka (nezaškrtnuté) aj `reg save`
  HKLM\SOFTWARE a HKLM\SYSTEM s odhadom veľkosti. Záloha sa uloží
  do `Backups/<run-id>/hives-<čas>/` tesne pred prvou DESTRUCTIVE
  akciou, zapíše sa do audit logu a reportu a `undo.ps1` uvedie
  priečinok s postupom ručnej obnovy offline (WinRE). PortableFix ju
  nikdy neobnoví sám - vrátila by všetky zmeny registra od zálohy, nielen
  tie jeho. Ak sa záloha nepodarí, aplikácia sa opýta, či DESTRUCTIVE
  akcie spustiť aj bez nej. Priečinok obsahuje celý register klienta
  vrátane uložených hesiel (napr. automatického prihlásenia) a boot
  kľúča - po zákazke ho zmažte alebo odovzdajte klientovi.
- **undo.ps1:** akcie s vratným účinkom (napr. reset hosts súboru,
  zastavenie služieb, zmena plánu napájania) priebežne zapisujú svoje
  undo príkazy do `Backups/<run-id>/undo.ps1` — v opačnom (LIFO)
  poradí, takže skript sa dá spustiť ako celok. Zapisuje sa po každej
  úspešnej akcii, takže aj pri páde aplikácie súbor odráža reálny stav.
  Tlačidlo *Vrátiť zmeny…* v histórii behov skript zobrazí aj s príkazom
  na spustenie; PortableFix ho sám nespúšťa. Príkaz ponúkne len vtedy, keď
  SHA-256 skriptu sedí s hodnotou, ktorú si beh s právami správcu uložil
  do `HKLM\SOFTWARE\PortableFix\UndoScripts` na tom istom počítači. Skript
  z behu bez práv správcu, zo staršej verzie alebo zmenený skript zobrazí
  ako neoverený, bez príkazu. Akcia `ops:` číta predošlé hodnoty zo súboru
  v priečinku aplikácie: beh ohlási SHA-256 tohto súboru a súbor, ktorý
  už nesedí, nedá žiadny krok undo.
- **Undo na presný pôvodný stav (deklaratívne `ops:`):** akcia v
  `actions.yaml` môže namiesto ručne písaného `command` uviesť zoznam
  operácií - `reg_set {path, name, type, value}`, `reg_delete {path,
  name}`, `service_start_type {name, start_type}` (`automatic`,
  `automatic_delayed`, `manual`, `disabled`) a `task_state {path,
  enabled}` - a voliteľne `ops_message`. PortableFix z nich vygeneruje
  príkaz, ktorý pred prvou zmenou zachytí živý stav (hodnotu aj typ,
  alebo že hodnota či kľúč neexistovali; typ štartu služby; či je úloha
  zapnutá) do `Backups/<run-id>/state/<akcia>.json` a až potom zmeny
  urobí. Undo sa po behu vygeneruje z tohto záznamu a vráti presne
  predošlý stav: hodnoty, ktoré predtým neexistovali, zmaže a kľúče,
  ktoré akcia vytvorila, odstráni (len ak sú prázdne). Zapíše sa aj
  vtedy, keď akcia zlyhá uprostred, takže vráti aj to, čo sa stihlo
  zmeniť. Náhľad v DRY-RUN („zmenilo by X z <teraz> na <nové>“) vzniká
  automaticky. Pri HKCU sa uloží SID používateľa a undo spustené pod iným
  používateľom tieto hodnoty preskočí. Cesty a názvy musia prejsť
  prísnymi pravidlami (len hive HKLM, HKCU, HKU, HKCR, žiadne zástupné
  znaky) a hodnoty sa do PowerShellu dostanú len ako literály; chybné
  `ops` zastavia načítanie modulu s presnou chybou. Takto sú prepísané
  registrové úpravy M09 (vizuálne efekty, End Task, Sticky Keys,
  klasické menu, HAGS, priorita popredia, Game DVR); ich undo predtým
  zapisovalo pevné predvolené hodnoty Windows alebo jedinú zálohu v
  `%ProgramData%`.
- **Audit log + report:** každá akcia sa zapisuje do
  `Logs/<run-id>.jsonl` a po každej dávke sa generuje HTML report
  do `Reports/`.
- **Auto-update:** pri behu ako zbalený `.exe` appka pri štarte ticho
  skontroluje GitHub Releases (`vxkShelby/portableFixer`); ak existuje
  novšia verzia, zobrazí dismissovateľný banner s ponukou stiahnuť a
  aplikovať. Sťahovanie beží na pozadí a nahradí celý balík (`App/`,
  `Modules/`, `Vendor/`, `PortableFix.cmd`) - `Data/settings.json`
  (jazyk, dry-run) sa zachová. Pri zlyhaní kontroly aktualizácií
  (offline, timeout) je ticho — nič nevypíše. Stiahnutý balík sa ešte
  pred zatvorením appky rozbalí vedľa inštalácie (`_update_stage`) a
  overí (štruktúra, voľné miesto, `Data/SHA256SUMS`); appka sa zavrie až
  vtedy, keď aktualizačný skript potvrdí, že naozaj beží. Ak sa to
  nepodarí, appka zostane otvorená a ukáže dôvod (napr. kód ukončenia
  PowerShellu a koniec jeho výstupu), priečinok s logmi a odkaz na ručné
  stiahnutie; pripravená aktualizácia zostane až do zatvorenia appky,
  takže ďalší pokus v tom istom spustení už nič nesťahuje. Kým beží
  dávka, zápis reportu, test rýchlosti, winget,
  odinštalovanie programov alebo vytváranie bodu obnovenia, appka
  odovzdanie aktualizácie odmietne a povie prečo. Zatvorenie appky počas sťahovania ho čisto preruší. Po
  aktualizácii sa appka spustí sama; kým aktualizácia beží, ručne
  spustená appka iba oznámi, že sa práve aktualizuje. S právami
  správcu na USB kľúči alebo pri inštalácii pre jedného používateľa
  aktualizátor spustí novú verziu, len ak `App/` stále zodpovedá
  podpísanému `SHA256SUMS`. Záznamy
  o aktualizácii sú v `%TEMP%\PortableFixUpdate` (`update_log_<pid>.txt`,
  `launch_<pid>.txt`) - čistenie temp súborov (`user_temp`) ich
  nemaže; staršie ako 14 dní appka pri štarte odstráni. Aktualizácia
  spustená s právami správcu zapisuje do
  `C:\Windows\Temp\PortableFixUpdateLog-*` (čistí ich `system_temp`).
- **Tichý režim (bez siete na pozadí):** prepínač v časti Nastavenia ›
  Aktualizácie a sieť, uložený v `Data/settings.json`
  (`quiet_mode`, predvolene vypnutý). Keď je zapnutý, appka sama od
  seba nekontaktuje sieť: vypne ping na 8.8.8.8 každé 4 s, kontrolu
  VPN (powershell.exe každých 60 s), kontrolu aktualizácií na GitHube
  pri štarte aj automatickú kontrolu winget. Hodí sa na firemnej sieti
  klienta, kde by opakovaný ping mohol spustiť alarm EDR. Ručné
  tlačidlá fungujú ďalej a sieť kontaktujú len po kliknutí:
  „Skontrolovať ping a VPN teraz“, „Skontrolovať aktualizácie“, „Test
  rýchlosti“ a „Obnoviť“ vo winget paneli. Stav režimu je vpravo
  v stavovom riadku. Po vypnutí režimu appka dobehne vynechanú kontrolu
  aktualizácií aj winget. Nezávisle od režimu sa pri minimalizovanom
  okne zastaví všetok polling panelu (CPU, RAM, senzory, ping, VPN)
  aj automatická kontrola winget a po obnovení okna sa hneď obnoví.
- **Ochrana pred zmazaním vlastných súborov:** akcie čistiace `%TEMP%`
  a `%WINDIR%\Temp` (`user_temp`, `system_temp`) rozpoznajú, ak appka
  beží zvnútra tohto priečinka, a jej priečinok vynechajú - ak sa to
  nedá bezpečne určiť (appka JE `%TEMP%`, alebo je presmerovaný cez
  junction/symlink), akcia sa radšej vôbec nespustí a appka to oznámi.
  Appka pri štarte tiež zaloguje vlastné cesty, a počas behu dávky
  kontroluje, či jej priečinok medzičasom nezmizol - ak áno, dávku
  okamžite zastaví namiesto tichého pokračovania.
- **Mazanie nejde cez junction ani symlink:** čistenie temp priečinkov,
  cache, Windows.old, zvyškov po upgrade, starých záloh Windows Update
  a tlačového frontu prechádza strom samo a junction, symlink či iný
  reparse point zmaže iba ako odkaz - nikdy nevojde dovnútra. Používateľ
  bez admin práv tak nemôže podstrčiť odkaz napr. na `C:\Windows\System32`
  a nechať ho vymazať zvýšeným čistením (trieda chyby CVE-2026-55567).
  Ak je odkazom samotný čistený priečinok (napr. podstrčený `C:\NVIDIA`),
  zmaže sa len odkaz a `takeown`/`icacls` sa nad ním nespustia.
  Odstránenie Windows.old a zvyškov po upgrade mení vlastníka a práva
  po jednom priečinku (nikdy rekurzívne cez odkaz) a len ak priečinok
  vlastní SYSTEM, TrustedInstaller alebo Administrators. Priečinok, ktorý
  vlastní bežný používateľ (mohol ho vytvoriť aj s odkazmi vnútri), akcia
  odmietne: nič nezmení ani nezmaže a skončí chybou. Podpriečinky
  používateľa (napr. starý profil) nechá s pôvodným vlastníkom a právami.
  Na veľkom Windows.old to môže trvať aj hodinu - akcia priebežne vypisuje
  postup. Aktualizácia PortableFix maže staré zálohy priečinkov tým istým
  spôsobom, bez prechodu cez odkaz.

## Keď aktualizácia zlyhá

Každý pokus o aktualizáciu zanechá záznamy v `%TEMP%\PortableFixUpdate`
(Win+R → `%TEMP%\PortableFixUpdate`); `<pid>` je číslo procesu appky,
ktorá aktualizáciu spustila:

- `launch_<pid>.txt` - ako appka spustila aktualizátor: na ktoré procesy
  čaká, použitý spôsob spustenia, údaje o Job Objecte, výsledok a kód
  ukončenia PowerShellu;
- `popen_launch_<pid>.log` - čo PowerShell vypísal pred spustením
  aktualizačného skriptu alebo namiesto neho (blokovanie politikou, chyba);
- `update_log_<pid>.txt` - kroky samotného aktualizátora: čakanie na
  zatvorenie appky, každý presun priečinka, výsledok a opätovné spustenie;
- `swap_<pid>_*.ps1` a `.json` - skript a úloha, ktorú vykonal.

Výsledok poslednej aktualizácie je aj v `Data\update_status.txt` vedľa
appky, kým ho neprečíta ďalšie spustenie. Pri hlásení problému zbaľ celý
priečinok `%TEMP%\PortableFixUpdate` (a `Data\update_status.txt`, ak tam
ešte je) do ZIP a prilož ho k
[issue na GitHube](https://github.com/vxkShelby/portableFixer/issues/new).
Appka spustená ako administrátor zapisuje tie isté súbory do nového
priečinka `C:\Windows\Temp\PortableFixUpdateLog-*`, ktorý môžu otvoriť len
administrátori.

Verzie 1.11.4 a staršie sa samé aktualizovať nevedia (appka sa zavrie a
nič sa nenainštaluje); tie treba raz aktualizovať ručne: zavri appku a
rozbaľ obsah priečinka `PortableFix` z `PortableFix-Portable.zip` do
priečinka appky (súbory nahraď - zip neobsahuje `Data\settings.json`,
takže nastavenia zostanú), alebo spusti `PortableFix-Setup.exe` do toho
istého priečinka. Rovnako postupuj, ak appka po štarte oznámi, že sa
pôvodnú verziu nepodarilo úplne vrátiť (inštalácia potom môže obsahovať
zmes starých a nových súborov).

## Ak Windows alebo antivírus blokuje PortableFix

`PortableFix.exe` ani `PortableFix-Setup.exe` zatiaľ nie sú podpísané
certifikátom na podpisovanie kódu (Authenticode), preto ich Windows
pozná len podľa hashu súboru a každá nová verzia začína bez reputácie.

- **SmartScreen** („Systém Windows ochránil váš počítač“): kliknite na
  **Ďalšie informácie** → **Spustiť aj tak**. Najprv si overte, že súbor
  je pravý (nižšie). Pri portable verzii pomôže odblokovať stiahnutý zip
  ešte pred rozbalením (pravým tlačidlom → Vlastnosti → **Odblokovať**),
  potom sa SmartScreen pri spustení z USB nepýta.
- **Smart App Control** (Windows 11) nepodpísanú aplikáciu, ktorú nepozná,
  zablokuje bez možnosti „Spustiť aj tak“. Na takom počítači PortableFix
  nespustíte, kým nebude podpísaný. Smart App Control kvôli tomu
  nevypínajte na počítači klienta bez jeho súhlasu - na niektorých
  verziách Windows 11 sa dá znova zapnúť až preinštalovaním systému.
- **Antivírus** môže zbalenú Python appku (PyInstaller onefile, ktorá
  žiada práva administrátora) označiť ako podozrivú, hoci nič škodlivé
  nerobí. Súbor najprv overte, potom ho dajte do výnimiek antivírusu.

**Overenie, že súbor pochádza z tohto repozitára** (PowerShell):

```powershell
# hash musí byť rovnaký ako prvý riadok .sha256 z toho istého releasu
Get-FileHash .\PortableFix-Portable.zip
Get-Content .\PortableFix-Portable.zip.sha256 -TotalCount 1
# podpísaný pôvod buildu (GitHub CLI): ktorý workflow a commit ho zostavil
gh attestation verify .\PortableFix-Portable.zip --repo vxkShelby/portableFixer
gh attestation verify .\PortableFix-Setup.exe --repo vxkShelby/portableFixer
```

Attestation majú zip, inštalátor a `App\pfx.exe`. Hash samotného `App\PortableFix.exe`
je po rozbalení v `Data\SHA256SUMS` (podpísaný release kľúčom), ktorý
appka pri štarte sama kontroluje; ručne ho porovnáte cez
`Get-FileHash .\App\PortableFix.exe`.

**Falošný poplach** nahláste výrobcovi antivírusu: Microsoft Defender cez
[Microsoft Security Intelligence - odoslanie súboru](https://www.microsoft.com/en-us/wdsi/filesubmission)
(ako „Software developer“ alebo „Home customer“, voľba „Incorrectly
detected as malware“), ostatné antivírusy cez formulár na falošné
poplachy na ich webe. Pridajte odkaz na release a výsledok overenia.
Dajte vedieť aj v [issue na GitHube](https://github.com/vxkShelby/portableFixer/issues/new)
(názov antivírusu, názov detekcie, verzia PortableFixu).

## Code signing policy (zásady podpisovania kódu)

PortableFix **zatiaľ nie je podpísaný**. Projekt žiada SignPath Foundation
o bezplatný certifikát pre open source. Po schválení budú releasy uvádzať:
Free code signing provided by [SignPath.io](https://about.signpath.io/),
certificate by [SignPath Foundation](https://signpath.org/) (bezplatné
podpisovanie kódu poskytuje SignPath.io, certifikát vydáva SignPath
Foundation).

- Podpisujú sa len `PortableFix.exe`, `pfx.exe` a `PortableFix-Setup.exe` zostavené
  release workflowom v GitHub Actions z tohto repozitára; každú žiadosť
  o podpis schvaľuje človek ručne.
- Committers and reviewers (autori a recenzenti):
  [vxkShelby](https://github.com/vxkShelby). Approvers (schvaľovatelia):
  [vxkShelby](https://github.com/vxkShelby).
- Zásady ochrany súkromia: tento program neprenáša žiadne informácie do
  iných sieťových systémov, pokiaľ si to výslovne nevyžiada používateľ
  alebo osoba, ktorá ho inštaluje či obsluhuje. Automatická kontrola
  aktualizácií, ping, kontrola VPN a winget neposielajú žiadne údaje
  používateľa a Tichý režim ich vypne.

Celé zásady vrátane toho, čo appka kontaktuje, sú v
[docs/CODE_SIGNING.md](docs/CODE_SIGNING.md) (po anglicky).

## Licencia

PortableFix je licencovaný pod [licenciou MIT](LICENSE). Komponenty
tretích strán a ich licencie sú v
[Vendor/THIRD_PARTY_NOTICES.md](Vendor/THIRD_PARTY_NOTICES.md), ktorý sa
dodáva aj s appkou.

## Logy a uchovávanie údajov

PortableFix ukladá na USB (alebo do `%LOCALAPPDATA%\PortableFix`, ak USB
nie je zapisovateľné) údaje o každom behu, označené jeho run-id:

- `Logs/<run-id>.jsonl` - audit log, `Logs/<run-id>_msi/` - logy
  odinštalovania MSI;
- `Reports/` - HTML/JSON reporty, verzie pre klienta a balíky na
  odovzdanie;
- `Backups/<run-id>/` - zálohy registrov, `undo.ps1`, zálohy položiek;
- v koreni USB `PortableFix_Backups/` (zálohy súborov používateľa) a
  `PortableFix_ReinstallPrep/` (Wi-Fi heslá a OEM kľúč v čitateľnom texte).

Tieto údaje sa **samé nemažú** - zostávajú, kým ich nevymaže technik.
Automaticky sa obmieňajú len logy samotnej appky:

- `Logs/native_crash.log` - natívny pád aktuálneho spustenia; pri ďalšom
  štarte sa neprázdny presunie do `native_crash.prev.log` (drží sa len
  jedno predošlé);
- `Logs/qt.log` - varovania Qt, najviac 512 kB na spustenie; väčší sa pri
  štarte zmaže a začne odznova;
- `Logs/crash.log` - Python výnimky, pridávajú sa na koniec;
- `%TEMP%\PortableFixUpdate` - záznamy aktualizácií staršie ako 14 dní
  appka pri štarte zmaže.

**Mazanie údajov klientov:** v ponuke nastavení **Vymazať údaje
klientov…** - filter „Staršie ako (dní)“ a „Len tento počítač“, zoznam
položiek s veľkosťou a potvrdenie pred natrvalým zmazaním; aktuálny beh
sa nikdy nemaže. Z príkazového riadka to isté:

```powershell
App\PortableFix.exe --purge-client-data --older-than 30         # len vypíše, čo by zmazal
App\PortableFix.exe --purge-client-data --older-than 30 --yes   # zmaže
```

`--pc <názov>` obmedzí mazanie na jeden počítač. Mažú sa len priame
položky uvedených priečinkov, nikdy nič cez junction alebo symlink.
S právami správcu sa z registra zmaže aj SHA-256 každého zmazaného
`undo.ps1`. Ak
USB nie je chránené BitLockerom, appka na to pri mazaní upozorní -
údaje klientov na ňom prečíta každý, kto ho má v rukách.

## Štruktúra priečinkov

```
PortableFix/
  PortableFix.cmd        spúšťač
  main.py                vstupný bod
  portablefix/           aplikačný kód
  Modules/<id>/actions.yaml   deklaratívne katalógy akcií
  UserModules/<id>/actions.yaml  vlastné akcie dielne (aktualizácia ich nemení)
  Vendor/                 LibreHardwareMonitorLib (voliteľné HW senzory)
  Data/                  settings.json, SHA256SUMS, pending_batch.json (runtime)
  Logs/                  audit logy (runtime)
  Reports/               HTML reporty (runtime)
  Backups/               undo.ps1 skripty (runtime)
  scripts/build.ps1      PyInstaller build
```

Ak USB nie je zapisovateľné, runtime priečinky sa presunú do
`%LOCALAPPDATA%\PortableFix` (ak nejde ani ten, do `%TEMP%\PortableFix`);
aplikácia pri štarte ukáže, kam. Údaje, ktoré verzia 1.25 a staršie nechali
v `%TEMP%\PortableFix`, sa tam raz presunú; ak sa to nedá, používajú sa
ďalej na pôvodnom mieste. Ak je `%TEMP%` mimo vášho profilu, môžu tam
zapisovať aj iní používatelia: tieto údaje ostanú bez zmeny a nepoužijú sa.

## Build

```powershell
pip install -r requirements-build.txt
.\scripts\build.ps1                  # vývojový build
.\scripts\build.ps1 -Tag v1.12.0     # build releasu - len s kľúčom, pozri nižšie
```

(Z PowerShellu v koreni repozitára; ak sú skripty blokované, najprv
`Set-ExecutionPolicy -Scope Process Bypass`.) `scripts/build.ps1` je jedna
pevne zoradená postupnosť krokov, ktorá sa zastaví pri prvom zlyhanom:

1. `portablefix/version.py`, `installer/PortableFix.iss` a `-Tag` musia
   uvádzať tú istú verziu a použitý PyInstaller musí byť ten, ktorý je
   zafixovaný v `requirements-build.txt`; s `-Tag` musí byť nastavená
   premenná `PORTABLEFIX_RELEASE_SIGNING_KEY` (inak build ani nezačne);
2. `App/PortableFix.exe` (PyInstaller onefile, jeden spustiteľný súbor,
   žiadny `_internal` podpriečinok, bez UPX) podľa `scripts/PortableFix.spec`,
   ktorý vynechá nepoužívané Qt DLL, pluginy a preklady;
   `scripts/check_exe_budget.py` potom build zastaví, ak exe prekročí
   limit veľkosti alebo je v ňom vynechaný súbor; voliteľne podpísaný
   (`-SignCommand`). Ešte predtým `App/pfx.exe`, engine v Ruste
   (`cargo auditable build --locked`): potrebuje rustup, MSVC linker a
   `scripts\install_cargo_auditable.ps1`; vývojový build bez nich spusti s
   `-NoEngine` (s `-Tag` sa nedá);
3. `Data/SHA256SUMS` a jeho ed25519 podpis (`scripts/sign_release.py`),
   potom `scripts/verify_release.py --tree` (manifest presne zodpovedá
   `App/`, `Modules/` a `Vendor/`);
4. `Output/PortableFix-Portable.zip` (+ `.sha256`, tiež podpísaný - pokrýva
   celý zip vrátane `PortableFix.cmd` a `Data/`), potom
   `verify_release.py --zip`, ktorý zip rozbalí tým istým kódom, aký
   používa aktualizátor u klientov (vrátane overenia podpisu), a
   skontroluje, že `Data/` obsahuje len povolené súbory. Čas každej
   položky v zipe je pevný, takže z rovnakých súborov vznikne rovnaký zip;
   znovu zostavené exe sa však môže líšiť, preto porovnávaj podpísaný
   `.sha256` a `Data/SHA256SUMS`, nie znovu zostavený zip;
5. `Output/PortableFix-Setup.exe` cez Inno Setup (`ISCC.exe`, s `-Tag`
   povinný; vývojový build bez neho inštalátor preskočí), voliteľne
   podpísaný.

`-Python` určí interpreter, ak `python` nie je ten, v ktorom je
nainštalovaný `requirements-build.txt`.

**Podpisový kľúč (research G32):** súkromná časť ed25519 release kľúča
existuje len ako GitHub Actions secret `PORTABLEFIX_RELEASE_SIGNING_KEY`
(base64 32-bajtový seed), preto sa release builduje workflowom
`.github/workflows/release.yml` (pozri „Release proces“). Podpis je
posledný riadok podpísaného súboru (`ed25519:<base64>`), nie samostatný
`.sig`: klienti do 1.14 si pri aktualizácii inštalujú len vymenované súbory
z `Data/`, takže samostatný súbor by k nim nikdy nedošiel, a tento riadok ich
parsery preskočia. Vývojový build bez kľúča je nepodpísaný, `verify_release.py
--zip` preskočí a žiadny aktualizátor ho nenainštaluje; spustený zo zdrojákov
funguje ako doteraz. Pri výmene kľúča treba zmeniť `PUBLIC_KEY` v
`portablefix/signing.py` a vydať verziu podpísanú **starým** kľúčom -
nainštalované kópie iný kľúč neprijmú.

## Manuálne kroky pred distribúciou

Tieto kroky vyžadujú zdroje mimo repozitára a robia sa ručne:

1. **Podpísanie kódu** — `App\PortableFix.exe` ani `PortableFix-Setup.exe`
   **nie sú podpísané** (nebola podpísaná ani vydaná verzia 1.11.4), takže
   SmartScreen a Smart App Control môžu pri prvom spustení varovať.
   `Data\PortableFix-SelfSigned.cer` nie je podpisom ničoho, čo sa
   distribuuje - neimportuj ho do žiadneho úložiska certifikátov. Na
   distribúciu bez varovaní treba komerčný certifikát na podpisovanie kódu
   (OV/EV); `build.ps1` potom podpíše tieto súbory aj `pfx.exe` na správnom mieste
   postupnosti - exe ešte pred vygenerovaním `Data/SHA256SUMS`, pretože exe
   podpísané dodatočne už nesedí so svojím manifestom a každá kópia ho
   hlási ako zmenený:
   ```powershell
   .\scripts\build.ps1 -Tag v1.12.0 -SignCommand { param($File) signtool sign /fd SHA256 /a /tr http://timestamp.digicert.com /td SHA256 $File }
   ```
2. **VM test** — otestuj na čistej inštalácii Windows 10 aj 11
   (bez admin práv aj s nimi): štart aplikácie, DRY-RUN dávka,
   ostrá SAFE dávka, kontrola vygenerovaného reportu a undo.ps1.

## Release proces (nová verzia s auto-update)

V tomto poradí - každý krok predpokladá, že predchádzajúci prešiel:

1. Zvýš `APP_VERSION` v `portablefix/version.py` **a** `MyAppVersion`
   v `installer/PortableFix.iss` - kým sa líšia, `build.ps1` odmietne
   build spustiť. Do `CHANGELOG.md` pridaj časť pre novú verziu.
2. Pushni commit releasu na `main` a spusti workflow **Release build**
   (Actions > Release build > Run workflow, vstup `tag` = `v<verzia>`,
   alebo `gh workflow run release.yml -f tag=v<verzia>`). Ten na čistom
   Windows runneri spustí `.\scripts\build.ps1 -Tag v<verzia>` s kľúčom
   `PORTABLEFIX_RELEASE_SIGNING_KEY` zo secrets (Inno Setup si doinštaluje)
   a vytvorí **draft** release so štyrmi assetmi. Podpisový job beží v
   prostredí `release` a čaká, kým ho vlastník schváli (stránka behu >
   Review deployments). Ak ktorýkoľvek krok zlyhá,
   nič nezverejňuj. Lokálny `build.ps1 -Tag` bez kľúča v premennej
   prostredia odmietne začať - nepodpísaný release by žiadny klient
   nenainštaloval. Authenticode (`-SignCommand`) workflow nerobí, kým
   neexistuje certifikát (pozri „Manuálne kroky pred distribúciou“); nikdy
   nepodpisuj dodatočne - kontrolné súčty a zip by už nesedeli s exe.
3. Stiahni zip a `.sha256` z draftu (`gh release download v<verzia> -D Output --clobber`) a
   vyskúšaj skutočnú aktualizáciu na tomto zipe vývojárskym prepínačom
   (nižšie), spustenú z kópie **predchádzajúcej** verzie - u používateľov
   súbory vymieňa práve jej kód (pri 1.12.0, ktorej predchodcovia sa sami
   aktualizovať nevedia, z kópie nového buildu): Windows 10 aj 11,
   USB kľúč spustený cez `PortableFix.cmd`, inštalácia pre jedného
   používateľa, inštalácia do Program Files cez „Reštartovať ako
   administrátor“, cesta s `’` a `[ ]` a raz počas bežiacej winget
   aktualizácie (appka musí odovzdanie odmietnuť).
4. CI musí byť pre commit releasu zelené: job `test` (vrátane testov so
   skutočným spustením PowerShellu a odovzdaním aktualizácie),
   `frozen-update-e2e` (appka zbalená PyInstallerom sa sama aktualizuje a
   znova spustí) aj workflow **Rust** (z neho je `App\pfx.exe`; bez jeho
   zeleného behu release build nezačne). Bez prvých dvoch nikdy netvrď, že je aktualizácia opravená.
5. V drafte nahraď riadok „Draft - test before publishing“ poznámkami
   k vydaniu (časť verzie z `CHANGELOG.md`), blok SHA-256 pod nimi nechaj,
   a draft zverejni (`Publish release`). Assety
   nemeň a nenahrádzaj - workflow ich nahral presne s menami, ktoré
   auto-update aj inštalátor hľadajú (podľa fixného mena, nie verzie), a
   `.sha256` nesie podpis, ktorý by ručná úprava zničila:
   - `PortableFix-Portable.zip` — toto sťahuje aj auto-update mechanizmus
   - `PortableFix-Portable.zip.sha256` (podpísaný release kľúčom)
   - `PortableFix-Setup.exe` — inštalátor pre bežných používateľov
   - `PortableFix-Setup.exe.sha256` (iba informatívny kontrolný súčet pre ľudí, nepodpísaný; appka ho nečíta)
6. Po zverejnení aktualizuj jednu skutočnú inštaláciu predchádzajúcej
   verzie priamo z appky a odlož si jej záznamy z
   `%TEMP%\PortableFixUpdate` (pozri „Keď aktualizácia zlyhá“). 1.12.0 sa
   musí nainštalovať ručne; prvá skutočná samoaktualizácia je z 1.12.0 na
   nasledujúci release.

**Dôležité:** ak sa release vytvorí bez `.sha256` assetu, auto-update
sťahovanie odmietne (fail-closed, banner "Stiahnutie zlyhalo") namiesto
aplikovania neoverenej aktualizácie — no bez neho sa aktualizácia vôbec
nedostane k používateľom, takže krok 5 nikdy nevynechaj. Rovnako
(fail-closed) od verzie s research G32 odmietne `.sha256` bez platného
podpisu release kľúča a pri rozbaľovaní aj `Data/SHA256SUMS` bez neho -
preto release vždy len z workflowu. Klienti 1.14 a starší podpis
nekontrolujú (riadok s podpisom ich parsery preskočia), takže prvá
verzia s G32 sa k nim dostane bežnou aktualizáciou.

Auto-update od tejto verzie sťahuje **celý balík** (exe + Data + Modules),
nie len samotné `.exe` — takto sa k už nainštalovaným kópiám dostanú aj
nové/zmenené moduly, nielen zmeny v Python kóde. `App/`, `Modules/`,
`Vendor/` a `PortableFix.cmd` sa nahradia; z `Data/` sa inštalujú len
`SHA256SUMS`, `PortableFix-SelfSigned.cer` a `.gitkeep`, takže
`Data/settings.json` (jazyk, dry-run) a ostatné súbory používateľa zostanú
nedotknuté. Verzie 1.11.4 a staršie sa samé aktualizovať nevedia (chyba pri
spúšťaní aktualizačného skriptu) — z nich treba raz aktualizovať ručne
(pozri „Keď aktualizácia zlyhá“).

Pred zverejnením releasu sa dá skutočná aktualizácia vyskúšať na
lokálnom zipe - rovnakým postupom (overenie, rozbalenie, otázka na
reštart, odovzdanie aktualizátoru), aký appka použije pre stiahnutý balík.
Zip musí byť podpísaný (z draftu, krok 2-3) - nepodpísaný `Data/SHA256SUMS`
z lokálneho vývojového buildu appka pri rozbaľovaní odmietne:

```powershell
Expand-Archive Output\PortableFix-Portable.zip C:\PFTest   # alebo starší release
$env:PORTABLEFIX_DEV_UPDATE = "1"
C:\PFTest\PortableFix\App\PortableFix.exe --update-from-zip Output\PortableFix-Portable.zip --sha256 (Get-FileHash Output\PortableFix-Portable.zip).Hash
```

Vždy na kópii, nikdy nie priamo z repozitára: aktualizácia nahradí `App`,
`Modules` a `Vendor` v priečinku, z ktorého exe beží, a staré priečinky
natrvalo zmaže - v repozitári by prišli aj o neuložené úpravy. Spustenie
z priečinka s `.git` appka odmietne. Bez `PORTABLEFIX_DEV_UPDATE=1` appka
tieto parametre ignoruje.

## Vývoj

```powershell
pip install -r requirements.txt -r requirements-dev.txt
# rovnaké tri kroky ako v CI (.github/workflows/tests.yml)
python -m pytest tests/ --deselect tests/test_gui_main_window.py --deselect tests/test_gui_target_user.py --deselect tests/test_executor.py --deselect tests/test_update_spawn_windows.py --deselect tests/test_frozen_update_e2e.py -q --timeout=300
python -m pytest tests/test_update_spawn_windows.py -s -q --timeout=240
python -m pytest tests/test_gui_main_window.py::test_name -q --timeout=90   # CI: každý GUI/executor test v samostatnom procese
```

`tests/test_update_spawn_windows.py` (len na Windows) spúšťa skutočný
`powershell.exe` a prejde celé odovzdanie aktualizácie - rozbalenie,
potvrdenie spustenia, výmenu a opätovné spustenie - aj z problematických
ciest a vnútri Job Objectu, ktorý pri zatvorení zabíja svoje procesy.
`tests/test_frozen_update_e2e.py` beží len v CI jobe `frozen-update-e2e`,
ktorý `tests/frozen/probe_app.py` dvakrát zbalí PyInstallerom.
`tests/test_verify_release.py` testuje `scripts/verify_release.py`.

`tests/test_update_swap_script.py` spúšťa statický aktualizačný skript
naozaj - na Windows cez PowerShell 5.1, inde cez `pwsh` (cestu k nemu
možno zadať v `PORTABLEFIX_TEST_PWSH`); bez PowerShellu sa tieto testy
preskočia. `PORTABLEFIX_TEST_RELEASE_ZIP=<cesta k PortableFix-Portable.zip>`
overí skutočný release zip rovnakými pravidlami, aké používa appka.

`pyproject.toml` nastavuje limit 120 s na test (`pytest-timeout` z
`requirements-dev.txt`) a po 100 s vypíše zásobníky všetkých vlákien, takže
zaseknutý test sa prezradí namiesto toho, aby zastavil celý beh. CI spúšťa
každý test z `tests/test_gui_main_window.py`, `tests/test_gui_target_user.py`
a `tests/test_executor.py` v samostatnom procese a zopakuje ho raz, len keď
jeho proces spadol (návratový kód mimo pytestových 0-5); test, ktorý prejde
až na druhý pokus, zanechá varovanie s výstupom prvého pokusu. Tieto súbory
spúšťajú reálne PowerShell procesy cez `QThread` runnery
(`portablefix/executor.py`) a runner zničený počas behu zhodí celý proces
(STATUS_STACK_BUFFER_OVERRUN, bez tracebacku). Známu príčinu - skutočné
sysinfo sondy, ktoré prežili 5 s čakanie v `MainWindow.closeEvent` -
`tests/conftest.py` pre každý Qt test nahrádza pevnými hodnotami; ak sa
crash aj tak objaví, spusti postihnutý test samostatne
(`python -m pytest tests/test_gui_main_window.py::test_name`).

## Dev tooling: self-improve loop

Jednorazové nastavenie pre každý klon, na zapnutie lokálneho
self-improve git hooku (pozri
`docs/superpowers/specs/2026-09-13-self-improve-loop-design.md`):

```bash
git config core.hooksPath .githooks
```

Po každom commite toto skontroluje reálne signály (zlyhávajúce testy,
opakované fix commity, nové záznamy v crash.log) a — len ak nejaký
nájde — zavolá lokálny Archon CLI workflow, ktorý vec preskúma,
opraví a otvorí PR. Nikdy nič nemerguje a nikdy nebeží v CI. Vyžaduje
lokálne nainštalovaný Archon CLI (`archon doctor` by mal prejsť — pozri
`docs/superpowers/specs/2026-09-13-archon-cli-findings.md`).

## Známe obmedzenia

- Na hive prihláseného používateľa (`$__pfUserHive`) sú prevedené len
  niektoré akcie: M13, M07, M12 *reset proxy*, M16 (doplnky, profil
  Outlooku), M08 *obnova Task Managera a Regeditu*, M17, M09 *Storage
  Sense*, všetky akcie `ops:` a programy používateľa v odinštalátore. HKCU v ďalších moduloch stále znamená účet, pod ktorým
  PortableFix beží: prehľady v M01, M05 (ESU), M22, súpis autoštartu v
  snímke „pred/po“ (nové položky od minulej návštevy), priečinky M18
  (zálohy) (ESU aspoň vypíše, do koho profilu
  siaha). Odstraňovanie AppX balíkov v M13 platí pre účet procesu.
  Akcia M16 vypína doplnky len prihláseného používateľa, nie tie za celý
  počítač (HKLM). Akcie M02 pre cache používateľa v prípade „cez rameno“
  odmietnu bežať namiesto toho, aby cielili na profil prihláseného
  používateľa.
- Undo pokrýva len akcie so statickým vratným príkazom alebo s `ops:`
  (tie vrátia presný pôvodný stav); DISM/SFC/chkdsk opravy sú z princípu
  nevratné (kryje ich bod obnovenia). Plány napájania, zastavenie služieb
  a Storage Sense v M09 zatiaľ `ops` nepoužívajú (powercfg, stav služby
  a podmienka politiky sa nimi vyjadriť nedajú).
- Undo pri kombinovaných akciách (napr. zastavenie 4 služieb naraz) sa
  zapíše len pri plnom úspechu akcie.
- `regsvr32`/`UsoClient` kroky v M05 hlásia úspech aj pri tichom
  zlyhaní (neblokujúce procesy).

# Windows PowerShell 5.1 (it has the managed UI Automation client). Runs on a throw-away CI machine ONLY:
# it switches the machine's High Contrast theme. Never run it on a real PC.
param([Parameter(Mandatory)][string]$Exe, [Parameter(Mandatory)][string]$ExeO3, [Parameter(Mandatory)][string]$Out, [string]$Glyphs = 'false')
$ErrorActionPreference = 'Stop'
if (-not $env:GITHUB_ACTIONS) { throw 'CI only: this script changes the High Contrast setting' }
Add-Type -AssemblyName System.Drawing, System.Windows.Forms, UIAutomationClient, UIAutomationTypes
Add-Type -ReferencedAssemblies System.Drawing @'
using System; using System.Diagnostics; using System.Drawing; using System.Runtime.InteropServices; using System.Text; using System.Threading;
public static class N {
  [StructLayout(LayoutKind.Sequential)] public struct R { public int L, T, Rt, B; }
  [StructLayout(LayoutKind.Sequential)] public struct P { public int X, Y; }
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] public struct HC { public int cb; public int flags; public string scheme; }
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out R r);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref P p);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr h);
  [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr h, IntPtr dc);
  [DllImport("user32.dll")] public static extern int GetSysColor(int i);
  [DllImport("gdi32.dll")] public static extern int GetPixel(IntPtr dc, int x, int y);
  [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern bool SystemParametersInfoW(int a, int b, ref HC c, int d);
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out int pid);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr h, int m, IntPtr w, IntPtr l);
  // Process.MainWindowHandle can return winit's helper window, so the window is found by its title.
  public static IntPtr Win(int pid) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((h, l) => { int q; GetWindowThreadProcessId(h, out q); if (q != pid || !IsWindowVisible(h)) return true;
      var s = new StringBuilder(99); GetWindowTextW(h, s, 99); if (!s.ToString().StartsWith("PortableFix")) return true; found = h; return false; }, IntPtr.Zero);
    return found;
  }
  // ms from CreateProcess to the first pixel of the accent strip on the screen (GDI colour, 0x00BBGGRR).
  public static double[] Start(string exe, string args, int colour) {
    var w = Stopwatch.StartNew();
    var p = Process.Start(new ProcessStartInfo(exe, args) { UseShellExecute = false });
    double window = -1;
    while (w.ElapsedMilliseconds < 30000) {
      if (p.HasExited) return new double[] { -1, -1, p.ExitCode };
      var h = Win(p.Id);
      if (h != IntPtr.Zero) {
        if (window < 0) window = w.Elapsed.TotalMilliseconds;
        var q = new P { X = 200, Y = 3 }; ClientToScreen(h, ref q);
        var dc = GetDC(IntPtr.Zero); int c = GetPixel(dc, q.X, q.Y); ReleaseDC(IntPtr.Zero, dc);
        if (c == colour) { var t = w.Elapsed.TotalMilliseconds; p.Kill(); p.WaitForExit(); return new double[] { window, t, 0 }; }
      }
      Thread.Sleep(1);
    }
    p.Kill(); p.WaitForExit(); return new double[] { window, -1, 0 };
  }
}
'@
[void][N]::SetProcessDPIAware()
New-Item -ItemType Directory -Force $Out | Out-Null
$log = Join-Path $Out 'measurements.txt'
function Say([string]$s) { Write-Host $s; Add-Content -LiteralPath $log -Value $s -Encoding UTF8 }
$inv = [Globalization.CultureInfo]::InvariantCulture
function F($n) { ([double]$n).ToString('0.0', $inv) }

function Open([string]$exe, [string]$arguments) {
  $p = Start-Process -FilePath $exe -ArgumentList $arguments -PassThru
  $null = $p.Handle
  $t = [Diagnostics.Stopwatch]::StartNew()
  while (($h = [N]::Win($p.Id)) -eq [IntPtr]::Zero) {
    if ($p.HasExited) { throw "exited with $($p.ExitCode): $arguments" }
    if ($t.Elapsed.TotalSeconds -gt 30) { throw "no window: $arguments" }
    Start-Sleep -Milliseconds 50
  }
  $p | Add-Member -NotePropertyName H -NotePropertyValue $h
  [void][N]::SetForegroundWindow($p.H)
  Start-Sleep -Milliseconds 1200
  $p
}
function Close($p) { if (-not $p.HasExited) { [void][N]::PostMessageW($p.H, 0x10, [IntPtr]::Zero, [IntPtr]::Zero); if (-not $p.WaitForExit(5000)) { Say 'did not close in 5 s: killed'; $p.Kill() } } }
function Shot($p, [string]$name) {
  $r = New-Object N+R; [void][N]::GetWindowRect($p.H, [ref]$r)
  $b = New-Object Drawing.Bitmap ($r.Rt - $r.L), ($r.B - $r.T)
  $g = [Drawing.Graphics]::FromImage($b); $g.CopyFromScreen($r.L, $r.T, 0, 0, $b.Size); $g.Dispose()
  $b.Save((Join-Path $Out "$name.png")); $b.Dispose()
}
function Idle($p, [string]$what) {
  Start-Sleep 5; $p.Refresh(); $c = $p.TotalProcessorTime.TotalMilliseconds
  Start-Sleep 30; $p.Refresh(); $d = $p.TotalProcessorTime.TotalMilliseconds - $c
  Say ("idle 30 s, {0}: CPU {1} ms ({2} % of one core), working set {3} MB, private {4} MB, threads {5}" -f $what, (F $d), ([double]($d / 300)).ToString('0.00', $inv), (F ($p.WorkingSet64 / 1MB)), (F ($p.PrivateMemorySize64 / 1MB)), $p.Threads.Count)
}

$A = [Windows.Automation.AutomationElement]
function Root($p) { $A::FromHandle($p.H) }
function Describe($e) {
  $c = $e.Current; $s = "$($c.ControlType.ProgrammaticName -replace 'ControlType\.','') '$($c.Name)'"
  $pt = $null
  if ($e.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$pt)) { $s += " toggle=$($pt.Current.ToggleState)" }
  if ($e.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pt)) { $s += " expand=$($pt.Current.ExpandCollapseState)" }
  if ($e.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pt)) { $s += " selected=$($pt.Current.IsSelected)" }
  if ($e.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pt)) { $s += ' invoke' }
  if ($e.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pt)) { $v = $pt.Current.Value; $s += " value($($v.Length) chars, readonly=$($pt.Current.IsReadOnly))" }
  if ($e.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern, [ref]$pt)) { $s += ' text' }
  if ($c.HelpText) { $s += " help='$($c.HelpText)'" }
  $s
}
function Tree($p, [string]$name) {
  $w = [Diagnostics.Stopwatch]::StartNew()
  $all = (Root $p).FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
  $lines = @($all | ForEach-Object { Describe $_ })
  Set-Content -LiteralPath (Join-Path $Out "uia_$name.txt") -Value $lines -Encoding UTF8
  $kinds = ($all | Group-Object { $_.Current.ControlType.ProgrammaticName -replace 'ControlType\.','' } | ForEach-Object { "$($_.Name)=$($_.Count)" }) -join ' '
  $noName = @($all | Where-Object { $_.Current.IsKeyboardFocusable -and -not $_.Current.Name }).Count
  Say "UIA tree ${name}: $($all.Count) elements in $($w.ElapsedMilliseconds) ms; $kinds; focusable without a name: $noName"
}
function Focused { try { Describe $A::FocusedElement } catch { "no focused element: $($_.Exception.Message)" } }
function Keys($p, [string]$k, [int]$ms = 250) {
  if ([N]::GetForegroundWindow() -ne $p.H) { [void][N]::SetForegroundWindow($p.H); Start-Sleep -Milliseconds 200 }
  [Windows.Forms.SendKeys]::SendWait($k); Start-Sleep -Milliseconds $ms
}

# --- symbols only (short run)
if ($Glyphs -eq 'true') {
  $names = (New-Object Drawing.Text.InstalledFontCollection).Families.Name
  foreach ($f in 'Segoe UI', 'Segoe UI Symbol', 'Segoe UI Emoji', 'Consolas') { Say "font installed: $f = $($names -contains $f)" }
  $p = Open $Exe '--lang en --theme light --tab 3'; Shot $p 'glyphs'; Close $p
  $p = Open $Exe '--lang en --theme light'
  foreach ($i in 1..12) { Keys $p '{TAB}' 100 }
  Keys $p ' '; Keys $p '{TAB}'; Keys $p '{DOWN}'; Keys $p ' '; Say (Focused); Shot $p 'glyphs_rows'; Close $p
  return
}

# --- machine
$os = Get-CimInstance Win32_OperatingSystem; $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
Say "machine: $($os.Caption) $($os.Version); $($cpu.Name), $($os.TotalVisibleMemorySize / 1MB -as [int]) GB; display adapters: $((Get-CimInstance Win32_VideoController).Name -join ', '); screen $([Windows.Forms.Screen]::PrimaryScreen.Bounds.Size)"
Say "exe opt-level z: $((Get-Item $Exe).Length) bytes; opt-level 3: $((Get-Item $ExeO3).Length) bytes"

# --- start time: a fresh copy each time is a new file for Defender and the file cache holds it already
foreach ($e in @(@('z', $Exe), @('3', $ExeO3))) {
  $rows = @(); foreach ($i in 1..10) { $rows += , [N]::Start($e[1], '--lang sk --theme light', 0x8C7000) }
  $px = @($rows | ForEach-Object { $_[1] }); $s = $px | Sort-Object
  Say "start to first painted pixel, opt-level $($e[0]), ms: $(($px | ForEach-Object { F $_ }) -join ' '); median $(F $s[4]), max $(F $s[9])"
}

# --- idle
$p = Open $Exe '--lang sk --theme light'
Idle $p 'action list, no screen reader'
Tree $p 'actions_sk'
Idle $p 'action list, UI Automation client attached'
Close $p

# --- bench
foreach ($e in @(@('z', $Exe), @('3', $ExeO3))) { foreach ($mode in 'list', 'text') {
  $j = Join-Path $Out "bench_${mode}_O$($e[0]).json"
  $p = Open $e[1] "--lang sk --theme light --console $mode --bench `"$j`""
  $t = [Diagnostics.Stopwatch]::StartNew()
  while (-not (Test-Path $j) -and $t.Elapsed.TotalSeconds -lt 420 -and -not $p.HasExited) { Start-Sleep -Milliseconds 500 }
  if (Test-Path $j) { Start-Sleep 1; Say "bench console=$mode opt-level $($e[0]): $(Get-Content -Raw $j)"; if ($e[0] -eq 'z') { Idle $p "console $mode, 20,000 lines" } }
  else { Say "bench console=$mode opt-level $($e[0]): NOT FINISHED (exited: $($p.HasExited))" }
  if ($e[0] -eq 'z' -and (Test-Path $j)) {
    Shot $p "console_${mode}_20000"
    try { Tree $p "console_${mode}_20000" } catch { Say "UIA tree console ${mode}: $($_.Exception.Message)" }
    $p.Refresh(); Say "console $mode after the UIA walk: private $(F ($p.PrivateMemorySize64 / 1MB)) MB"
  }
  Close $p
} }

# --- keyboard only
$p = Open $Exe '--lang sk --theme light'
Say 'keyboard walk, actions (key -> focused element as UI Automation reports it):'
foreach ($i in 1..16) { Keys $p '{TAB}'; Say "  Tab $i -> $(Focused)" }
$list = 0; Close $p
$p = Open $Exe '--lang sk --theme light'
foreach ($i in 1..13) { Keys $p '{TAB}'; if ((Focused) -match "expand=") { $list = $i; break } }
Say "  the action list is Tab stop $list"
foreach ($k in '{DOWN}', '{DOWN}', ' ', ' ', '{PGDN}', '{PGDN}', '{PGDN}', '{END}', '{HOME}', '{LEFT}', '{RIGHT}') { Keys $p $k; Say "  $k -> $(Focused)" }
Shot $p 'keyboard_actions'
Close $p
$p = Open $Exe '--lang en --theme light --tab 1'
foreach ($i in 1..14) { Keys $p '{TAB}'; if ((Focused) -match '^CheckBox') { break } }
foreach ($k in '{DOWN}', ' ', '{END}') { Keys $p $k; Say "  updates $k -> $(Focused)" }
Close $p

# --- select and copy in the console
foreach ($mode in 'list', 'text') {
  $p = Open $Exe "--lang en --theme light --tab 2 --console $mode"
  foreach ($e in (Root $p).FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)) {
    if ($e.Current.Name -eq 'Print 20,000 lines') { $e.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke(); break }
  }
  Start-Sleep $(if ($mode -eq 'list') { 8 } else { 60 })
  [Windows.Forms.Clipboard]::Clear()
  foreach ($i in 1..14) { Keys $p '{TAB}'; $f = Focused; if ($f -match "Action output|^ListItem|^Document|^Edit") { break } }
  Say "console $mode focus: $($f.Substring(0, [Math]::Min(160, $f.Length)))"
  Keys $p '^{HOME}' 500; if ($mode -eq 'list') { foreach ($k in '{HOME}', '{DOWN}', '{PGDN}', '{END}', '{UP}', '{HOME}') { Keys $p $k 500; Say "  console list $k -> $(Focused)" } }
  Keys $p '+{DOWN}' 500; Keys $p '+{DOWN}' 500; Shot $p "select_$mode"; Keys $p '^c' 800
  $c = [Windows.Forms.Clipboard]::GetText(); Say "console $mode, Shift+Down twice, Ctrl+C: $($c.Length) chars, $(@($c -split "`n").Count) lines, first: $(($c -split "`n")[0])"
  Keys $p '^a' 1500; Keys $p '^c' 3000
  $c = [Windows.Forms.Clipboard]::GetText(); Say "console $mode, Ctrl+A, Ctrl+C: $($c.Length) chars, $(@($c -split "`n").Count) lines"
  Close $p
}

# --- screenshots
$tabs = 'actions', 'updates', 'console', 'about'
function Shots([string]$theme, [string]$arg) {
  foreach ($lang in 'sk', 'en') { foreach ($t in 0..3) {
    if ($t -eq 3 -and $lang -eq 'en') { continue }
    $p = Open $Exe "--lang $lang --theme $arg --tab $t --console list"
    if ($t -eq 2) { foreach ($i in 1..4) { Keys $p '{TAB}' 100 } }
    Shot $p "${theme}_${lang}_$($tabs[$t])"; Close $p
  } }
}
Shots 'light' 'light'; Shots 'dark' 'dark'
$p = Open $Exe '--lang en --theme auto'
$hc = New-Object N+HC; $hc.cb = [Runtime.InteropServices.Marshal]::SizeOf($hc); $hc.flags = 1; $hc.scheme = 'High Contrast Black'
$ok = [N]::SystemParametersInfoW(0x43, $hc.cb, [ref]$hc, 3); Start-Sleep 8
Say "High Contrast on: call $ok; COLOR_WINDOW 0x$([N]::GetSysColor(5).ToString('X6')), COLOR_WINDOWTEXT 0x$([N]::GetSysColor(8).ToString('X6'))"
Shot $p 'hc_switched_while_open_before_focus'
$other = Start-Process notepad -PassThru; Start-Sleep 3; if (-not $other.HasExited) { $other.Kill() }
[void][N]::SetForegroundWindow($p.H); Start-Sleep 2
Shot $p 'hc_switched_while_open_after_focus'; Close $p
Shots 'hc' 'auto'
$hc.flags = 0; [void][N]::SystemParametersInfoW(0x43, $hc.cb, [ref]$hc, 3); Start-Sleep 5
New-Item -Force HKCU:\Software\Microsoft\Accessibility | Out-Null
Set-ItemProperty HKCU:\Software\Microsoft\Accessibility TextScaleFactor 175 -Type DWord
$p = Open $Exe '--lang sk --theme light'; Shot $p 'text_size_175'; Close $p
Say 'done'

# Diagnostic probe for the overlay's post-drag border artifact (odd/tasks S6).
#
# Reads the LIVE overlay window ("Allice Avatar") twice: once in its clean state,
# and once while the border artifact is visible after a drag. Prints the style
# words, window/client geometry (frame inset), the DWM non-client rendering
# policy, and every child window with its own styles and rect.
#
# Usage (from the repo root):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\overlay-border-probe.ps1
#
# 1. Show the avatar (tray -> Show avatar). Do NOT drag yet.
# 2. Run the script. It prints "run 1" (clean state) and then pauses.
# 3. Drag the avatar until the border shows. Keep it visible.
# 4. Press Enter in the console to print "run 2" (artifact state).
# 5. Paste BOTH runs back.

$src = @'
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Collections.Generic;

public class WinProbe {
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT { public int L, T, R, B; }

  delegate bool EnumProc(IntPtr h, IntPtr l);

  [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern int GetWindowLongW(IntPtr h, int i);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h, out RECT r);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetClassNameW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, EnumProc p2, IntPtr l);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int c);

  static IntPtr _hit;

  static bool Find(IntPtr h, IntPtr l) {
    StringBuilder sb = new StringBuilder(256);
    GetWindowTextW(h, sb, 256);
    if (sb.ToString() == "Allice Avatar") { _hit = h; return false; }
    return true;
  }

  static string RectStr(RECT r) { return (r.R - r.L) + "x" + (r.B - r.T) + " @ " + r.L + "," + r.T; }

  public static string Run() {
    _hit = IntPtr.Zero;
    EnumWindows(Find, IntPtr.Zero);
    if (_hit == IntPtr.Zero) return "NOT FOUND: no window titled 'Allice Avatar' (is the avatar shown?)";
    StringBuilder sb = new StringBuilder();
    int style = GetWindowLongW(_hit, -16);
    int ex = GetWindowLongW(_hit, -20);
    RECT wr; GetWindowRect(_hit, out wr);
    RECT cr; GetClientRect(_hit, out cr);
    int pol; int hr = DwmGetWindowAttribute(_hit, 1, out pol, 4);
    sb.AppendLine("visible         = " + IsWindowVisible(_hit));
    sb.AppendLine("style           = 0x" + style.ToString("X8"));
    sb.AppendLine("exstyle         = 0x" + ex.ToString("X8"));
    sb.AppendLine("window rect     = " + RectStr(wr));
    sb.AppendLine("client rect     = " + RectStr(cr));
    sb.AppendLine("frame inset     = L" + (cr.L - wr.L) + " T" + (cr.T - wr.T) + " R" + (wr.R - cr.R) + " B" + (wr.B - cr.B));
    sb.AppendLine("dwm nc policy   = " + pol + " (hr=0x" + hr.ToString("X") + "; 0=host 1=disabled 2=enabled)");
    List<IntPtr> kids = new List<IntPtr>();
    EnumChildWindows(_hit, delegate(IntPtr h, IntPtr l) { kids.Add(h); return true; }, IntPtr.Zero);
    foreach (IntPtr k in kids) {
      StringBuilder cn = new StringBuilder(256);
      GetClassNameW(k, cn, 256);
      RECT kr; GetWindowRect(k, out kr);
      sb.AppendLine("child " + cn.ToString()
        + " style=0x" + GetWindowLongW(k, -16).ToString("X8")
        + " ex=0x" + GetWindowLongW(k, -20).ToString("X8")
        + " rect=" + RectStr(kr));
    }
    return sb.ToString();
  }
}
'@
Add-Type -TypeDefinition $src

Write-Host "=== run 1: clean state (before any drag) ==="
[WinProbe]::Run()
Write-Host ""
Write-Host "Now drag the avatar until the border shows, keep it visible, then press Enter..."
Read-Host | Out-Null
Write-Host ""
Write-Host "=== run 2: with the border visible ==="
[WinProbe]::Run()

﻿# =====================================================================
#  Gray full-screen crosshair cursor for Windows
#  כוונת אפורה לעכבר עם קווים שחוצים את כל המסך
#
#  הפעלה:  לחיצה כפולה על Start-Crosshair.bat
#  הסתרה/הצגה: Ctrl + Alt + X   |   יציאה: אייקון ליד השעון > יציאה
# =====================================================================

# ----------------------------- הגדרות --------------------------------
# צבע אוטומטי: הכוונת בודקת את הרקע סביב העכבר ומתחלפת כדי לבלוט
$AutoColor     = $true      # $false = תמיד הצבע של $Color
$ColorOnDark   = '#A6A6A6'  # הצבע על רקע כהה (אפור בהיר)
$ColorOnLight  = '#4D4D4D'  # הצבע על רקע בהיר (אפור כהה)
$Color         = '#808080'  # הצבע כש-$AutoColor = $false
$Thickness     = 1          # עובי הקווים שחוצים את המסך (פיקסלים)
$RulerLength   = 80         # אורך הסרגל עם השנתות מכל צד של המרכז
$TickStep      = 6          # מרווח בין השנתות
$DotSize       = 6          # גודל הנקודה במרכז

# שקיפות: 1.0 = מלא לגמרי, 0.0 = בלתי נראה
$CenterOpacity = 1.0        # הקווים באמצע, ליד העכבר (1.0 = צבע מלא)
$EdgeOpacity   = 0.02       # הקווים בקצה המסך (כמעט 0, לא נעלמים לגמרי)
$FadeCurve     = 1.5        # מספר גדול = הצבע נשאר מלא יותר זמן ודוהה רק קרוב לקצה
$RulerOpacity  = 1.0        # השנתות באמצע (דוהות לכיוון קצה הסרגל)
$DotOpacity    = 1.0        # הנקודה במרכז

$ReplaceCursor = $true      # להחליף את החץ של ווינדוס בנקודה האפורה
# ---------------------------------------------------------------------

$code = @'
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

namespace GrayCrosshair
{
    internal static class Native
    {
        public const int WS_EX_TOPMOST = 0x8;
        public const int WS_EX_TRANSPARENT = 0x20;
        public const int WS_EX_TOOLWINDOW = 0x80;
        public const int WS_EX_LAYERED = 0x80000;
        public const int WS_EX_NOACTIVATE = 0x08000000;

        public const uint SWP_NOSIZE = 0x1;
        public const uint SWP_NOMOVE = 0x2;
        public const uint SWP_NOZORDER = 0x4;
        public const uint SWP_NOACTIVATE = 0x10;
        public const uint SWP_NOOWNERZORDER = 0x200;
        public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);

        public const int WH_MOUSE_LL = 14;
        public const int WM_MOUSEMOVE = 0x200;
        public const int WM_HOTKEY = 0x312;
        public const uint SPI_SETCURSORS = 0x57;
        public const uint ULW_ALPHA = 0x2;

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X; public int Y; }

        [StructLayout(LayoutKind.Sequential)]
        public struct SIZE { public int cx; public int cy; }

        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        public struct BLENDFUNCTION
        {
            public byte BlendOp;
            public byte BlendFlags;
            public byte SourceConstantAlpha;
            public byte AlphaFormat;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct BITMAPINFO
        {
            public uint biSize;
            public int biWidth;
            public int biHeight;
            public ushort biPlanes;
            public ushort biBitCount;
            public uint biCompression;
            public uint biSizeImage;
            public int biXPelsPerMeter;
            public int biYPelsPerMeter;
            public uint biClrUsed;
            public uint biClrImportant;
            public uint bmiColors;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct MSLLHOOKSTRUCT
        {
            public POINT pt;
            public uint mouseData;
            public uint flags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct ICONINFO
        {
            public bool fIcon;
            public int xHotspot;
            public int yHotspot;
            public IntPtr hbmMask;
            public IntPtr hbmColor;
        }

        public delegate IntPtr LowLevelMouseProc(int nCode, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool UpdateLayeredWindow(IntPtr hwnd, IntPtr hdcDst, ref POINT pptDst, ref SIZE psize,
            IntPtr hdcSrc, ref POINT pptSrc, uint crKey, ref BLENDFUNCTION pblend, uint dwFlags);
        [DllImport("user32.dll")]
        public static extern IntPtr GetDC(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
        [DllImport("gdi32.dll")]
        public static extern IntPtr CreateCompatibleDC(IntPtr hdc);
        [DllImport("gdi32.dll")]
        public static extern bool DeleteDC(IntPtr hdc);
        [DllImport("gdi32.dll")]
        public static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
        [DllImport("gdi32.dll")]
        public static extern IntPtr CreateDIBSection(IntPtr hdc, ref BITMAPINFO bmi, uint usage, out IntPtr bits, IntPtr section, uint offset);
        [DllImport("gdi32.dll")]
        public static extern bool DeleteObject(IntPtr h);

        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")]
        public static extern bool GetCursorPos(out POINT p);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern IntPtr SetWindowsHookEx(int idHook, LowLevelMouseProc fn, IntPtr hMod, uint threadId);
        [DllImport("user32.dll")]
        public static extern bool UnhookWindowsHookEx(IntPtr hhk);
        [DllImport("user32.dll")]
        public static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        public static extern IntPtr GetModuleHandle(string name);
        [DllImport("user32.dll")]
        public static extern bool RegisterHotKey(IntPtr hWnd, int id, uint mods, uint vk);
        [DllImport("user32.dll")]
        public static extern bool UnregisterHotKey(IntPtr hWnd, int id);
        [DllImport("user32.dll")]
        public static extern bool SetSystemCursor(IntPtr hcur, uint id);
        [DllImport("user32.dll")]
        public static extern IntPtr CopyIcon(IntPtr hIcon);
        [DllImport("user32.dll")]
        public static extern bool DestroyIcon(IntPtr hIcon);
        [DllImport("user32.dll")]
        public static extern bool GetIconInfo(IntPtr hIcon, out ICONINFO info);
        [DllImport("user32.dll")]
        public static extern IntPtr CreateIconIndirect(ref ICONINFO info);
        [DllImport("user32.dll")]
        public static extern bool SystemParametersInfo(uint action, uint param, IntPtr pv, uint winIni);
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();
        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        public struct MONITORINFO
        {
            public int cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public uint dwFlags;
        }

        [DllImport("user32.dll")]
        public static extern IntPtr MonitorFromPoint(POINT pt, uint flags);
        [DllImport("user32.dll")]
        public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO info);
        [DllImport("gdi32.dll")]
        public static extern bool BitBlt(IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, uint rop);
        [DllImport("gdi32.dll")]
        public static extern bool GdiFlush();
    }

    // A 32-bit premultiplied-alpha bitmap that is pushed to a layered window (per-pixel transparency).
    internal sealed class LayerSurface : IDisposable
    {
        public readonly int Width, Height;
        public readonly int[] Pixels;
        private IntPtr memDc, bmp, oldBmp, bits;

        public LayerSurface(int width, int height)
        {
            Width = Math.Max(1, width);
            Height = Math.Max(1, height);
            Pixels = new int[Width * Height];
            IntPtr screenDc = Native.GetDC(IntPtr.Zero);
            memDc = Native.CreateCompatibleDC(screenDc);
            Native.ReleaseDC(IntPtr.Zero, screenDc);
            Native.BITMAPINFO bi = new Native.BITMAPINFO();
            bi.biSize = 40;
            bi.biWidth = Width;
            bi.biHeight = -Height; // top-down rows
            bi.biPlanes = 1;
            bi.biBitCount = 32;
            bmp = Native.CreateDIBSection(memDc, ref bi, 0, out bits, IntPtr.Zero, 0);
            oldBmp = Native.SelectObject(memDc, bmp);
        }

        public void Push(IntPtr hwnd, int x, int y)
        {
            Marshal.Copy(Pixels, 0, bits, Pixels.Length);
            Native.POINT dst; dst.X = x; dst.Y = y;
            Native.SIZE size; size.cx = Width; size.cy = Height;
            Native.POINT src = new Native.POINT();
            Native.BLENDFUNCTION blend = new Native.BLENDFUNCTION();
            blend.SourceConstantAlpha = 255;
            blend.AlphaFormat = 1; // AC_SRC_ALPHA
            Native.UpdateLayeredWindow(hwnd, IntPtr.Zero, ref dst, ref size, memDc, ref src, 0, ref blend, Native.ULW_ALPHA);
        }

        // Copy a block of the screen (top-left at x, y) into Pixels.
        public bool CaptureScreen(int x, int y)
        {
            IntPtr screenDc = Native.GetDC(IntPtr.Zero);
            bool ok = Native.BitBlt(memDc, 0, 0, Width, Height, screenDc, x, y, 0x00CC0020 /*SRCCOPY*/);
            Native.ReleaseDC(IntPtr.Zero, screenDc);
            Native.GdiFlush();
            if (ok) Marshal.Copy(bits, Pixels, 0, Pixels.Length);
            return ok;
        }

        public void Dispose()
        {
            if (memDc == IntPtr.Zero) return;
            Native.SelectObject(memDc, oldBmp);
            Native.DeleteObject(bmp);
            Native.DeleteDC(memDc);
            memDc = IntPtr.Zero;
        }
    }

    // A borderless, click-through, always-on-top window that never takes focus.
    public class OverlayWindow : Form
    {
        public event EventHandler HotkeyPressed;

        public OverlayWindow()
        {
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            ControlBox = false;
            Text = string.Empty;
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.ExStyle |= Native.WS_EX_LAYERED | Native.WS_EX_TRANSPARENT | Native.WS_EX_TOOLWINDOW
                            | Native.WS_EX_NOACTIVATE | Native.WS_EX_TOPMOST;
                return cp;
            }
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Native.WM_HOTKEY && HotkeyPressed != null)
                HotkeyPressed(this, EventArgs.Empty);
            base.WndProc(ref m);
        }
    }

    public static class App
    {
        private static readonly uint[] CursorIds = { 32512 /*arrow*/, 32513 /*ibeam*/, 32515 /*cross*/, 32649 /*hand*/ };
        private const uint SwpMove = Native.SWP_NOSIZE | Native.SWP_NOZORDER | Native.SWP_NOACTIVATE | Native.SWP_NOOWNERZORDER;

        private static OverlayWindow hLine, vLine, ruler;
        private static LayerSurface hSurf, vSurf, rSurf;
        private static Rectangle screen;              // the monitor the mouse is on right now
        private static IntPtr monitor = IntPtr.Zero;
        private static bool rulerDirty = true;
        private static Color ink, inkOnDark, inkOnLight, fadeFrom;
        private static bool autoColor, lightBackground;
        private static int fadeStep = -1;
        private const int FadeSteps = 8;            // color change takes ~8 timer ticks (~120 ms)
        private const int SampleRadius = 48;
        private static LayerSurface sampler;
        private static int thickness, rulerLen, tickStep, dotSize;
        private static double centerA, edgeA, fadeCurve, rulerA, dotA;
        private static bool replaceCursor, visible = true, cursorReplaced;
        private static int lastX = int.MinValue, lastY = int.MinValue, tickCount;
        private static IntPtr hook = IntPtr.Zero, dotOnDark = IntPtr.Zero, dotOnLight = IntPtr.Zero;
        private static Native.LowLevelMouseProc hookProc;
        private static NotifyIcon tray;
        private static System.Windows.Forms.Timer timer;

        public static void Run(bool auto, string colorOnDark, string colorOnLight, string colorHex, int thick, int rulerLength, int step, int dot,
                               double centerOpacity, double edgeOpacity, double curve,
                               double rulerOpacity, double dotOpacity, bool replace)
        {
            bool isNew;
            using (Mutex mutex = new Mutex(true, "Local\\GrayFullScreenCrosshair", out isNew))
            {
                if (!isNew) return; // already running

                try { if (!Native.SetProcessDpiAwarenessContext(new IntPtr(-4))) Native.SetProcessDPIAware(); }
                catch { try { Native.SetProcessDPIAware(); } catch { } }

                autoColor = auto;
                inkOnDark = ColorTranslator.FromHtml(auto ? colorOnDark : colorHex);
                inkOnLight = ColorTranslator.FromHtml(auto ? colorOnLight : colorHex);
                ink = inkOnDark;
                thickness = Math.Max(1, thick);
                tickStep = Math.Max(2, step);
                rulerLen = Math.Max(tickStep, rulerLength);
                dotSize = Math.Max(1, dot);
                centerA = Clamp01(centerOpacity);
                edgeA = Math.Min(Clamp01(edgeOpacity), centerA);
                fadeCurve = Math.Max(0.1, curve);
                rulerA = Clamp01(rulerOpacity);
                dotA = Clamp01(dotOpacity);
                replaceCursor = replace;

                hLine = new OverlayWindow();
                vLine = new OverlayWindow();
                ruler = new OverlayWindow();
                ruler.HotkeyPressed += delegate { SetVisible(!visible); };
                hLine.Show(); vLine.Show(); ruler.Show();

                Native.POINT start;
                Native.GetCursorPos(out start);
                SelectMonitor(start.X, start.Y, true);

                // Ctrl + Alt + X toggles the crosshair
                Native.RegisterHotKey(ruler.Handle, 1, 0x1 | 0x2 | 0x4000, (uint)Keys.X);

                BuildTray();

                if (autoColor)
                {
                    sampler = new LayerSurface(2 * SampleRadius + 1, 2 * SampleRadius + 1);
                    CheckBackground(false);
                }
                if (replaceCursor)
                {
                    dotOnDark = MakeDotCursor(inkOnDark);
                    dotOnLight = MakeDotCursor(inkOnLight);
                }
                ApplyCursor();

                hookProc = HookCallback;
                hook = Native.SetWindowsHookEx(Native.WH_MOUSE_LL, hookProc, Native.GetModuleHandle("user32"), 0);

                timer = new System.Windows.Forms.Timer();
                timer.Interval = 15;
                timer.Tick += OnTimer;
                timer.Start();
                OnTimer(null, EventArgs.Empty);

                Application.ApplicationExit += delegate { Cleanup(); };
                AppDomain.CurrentDomain.ProcessExit += delegate { RestoreCursor(); };

                Application.Run();
            }
        }

        private static double Clamp01(double v) { return Math.Max(0.0, Math.Min(1.0, v)); }

        // Premultiplied ARGB pixel of the ink color at the given opacity.
        private static int Px(double alpha)
        {
            int a = (int)Math.Round(Clamp01(alpha) * 255);
            int r = ink.R * a / 255, g = ink.G * a / 255, b = ink.B * a / 255;
            return (a << 24) | (r << 16) | (g << 8) | b;
        }

        private static void ApplySizes()
        {
            if (hSurf != null) hSurf.Dispose();
            if (vSurf != null) vSurf.Dispose();
            if (rSurf != null) rSurf.Dispose();
            hSurf = new LayerSurface(screen.Width, thickness);
            vSurf = new LayerSurface(thickness, screen.Height);
            rSurf = new LayerSurface(2 * rulerLen + 1, 2 * rulerLen + 1);
            rulerDirty = true;
            lastX = int.MinValue; lastY = int.MinValue;
        }

        private static Rectangle MonitorRect(IntPtr mon)
        {
            Native.MONITORINFO mi = new Native.MONITORINFO();
            mi.cbSize = Marshal.SizeOf(typeof(Native.MONITORINFO));
            if (mon == IntPtr.Zero || !Native.GetMonitorInfo(mon, ref mi))
                return SystemInformation.VirtualScreen;
            return Rectangle.FromLTRB(mi.rcMonitor.Left, mi.rcMonitor.Top, mi.rcMonitor.Right, mi.rcMonitor.Bottom);
        }

        // The lines live only on the monitor that has the mouse; switch when the mouse moves to another one.
        private static void SelectMonitor(int x, int y, bool force)
        {
            Native.POINT pt; pt.X = x; pt.Y = y;
            IntPtr mon = Native.MonitorFromPoint(pt, 2 /*MONITOR_DEFAULTTONEAREST*/);
            if (mon == monitor && !force) return;
            monitor = mon;
            screen = MonitorRect(mon);
            ApplySizes();
        }

        // Fill a line so it is strongest at the cursor and fades toward each edge of the screen.
        private static void FillLine(LayerSurface s, int length, int center, bool horizontal)
        {
            center = Math.Max(0, Math.Min(length - 1, center));
            double before = center, after = length - 1 - center;
            for (int i = 0; i < length; i++)
            {
                int d = i - center;
                double span = d < 0 ? before : after;
                double t = span <= 0 ? 0 : Math.Min(1.0, Math.Abs(d) / span);
                int px = Px(edgeA + (centerA - edgeA) * (1.0 - Math.Pow(t, fadeCurve)));
                for (int k = 0; k < thickness; k++)
                {
                    if (horizontal) s.Pixels[k * length + i] = px;
                    else s.Pixels[i * thickness + k] = px;
                }
            }
        }

        // Tick marks around the center; they get lighter toward the ends of the ruler.
        // Anything that would spill onto another monitor is left out. (ox, oy) = window position on screen.
        private static void FillRuler(int ox, int oy)
        {
            int size = 2 * rulerLen + 1, c = rulerLen;
            LayerSurface s = rSurf;
            Array.Clear(s.Pixels, 0, s.Pixels.Length);
            int minCol = Math.Max(0, screen.Left - ox), maxCol = Math.Min(size - 1, screen.Right - 1 - ox);
            int minRow = Math.Max(0, screen.Top - oy), maxRow = Math.Min(size - 1, screen.Bottom - 1 - oy);
            int n = rulerLen / tickStep;
            for (int i = 1; i <= n; i++)
            {
                int d = i * tickStep;
                int half = (i % 5 == 0) ? 7 : 3;   // every 5th tick is longer
                int px = Px(rulerA * (1.0 - 0.92 * Math.Pow(d / (double)rulerLen, fadeCurve)));
                for (int k = -half; k <= half; k++)
                {
                    SetRulerPx(s, c + k, c - d, px, minRow, maxRow, minCol, maxCol);   // marks on the horizontal line
                    SetRulerPx(s, c + k, c + d, px, minRow, maxRow, minCol, maxCol);
                    SetRulerPx(s, c - d, c + k, px, minRow, maxRow, minCol, maxCol);   // marks on the vertical line
                    SetRulerPx(s, c + d, c + k, px, minRow, maxRow, minCol, maxCol);
                }
            }
        }

        private static void SetRulerPx(LayerSurface s, int row, int col, int px, int minRow, int maxRow, int minCol, int maxCol)
        {
            if (row < minRow || row > maxRow || col < minCol || col > maxCol) return;
            s.Pixels[row * s.Width + col] = px;
        }

        private static IntPtr HookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0 && wParam.ToInt32() == Native.WM_MOUSEMOVE)
            {
                Native.MSLLHOOKSTRUCT info = (Native.MSLLHOOKSTRUCT)Marshal.PtrToStructure(lParam, typeof(Native.MSLLHOOKSTRUCT));
                MoveTo(info.pt.X, info.pt.Y);
            }
            return Native.CallNextHookEx(hook, nCode, wParam, lParam);
        }

        private static void OnTimer(object sender, EventArgs e)
        {
            Native.POINT p;
            if (Native.GetCursorPos(out p)) MoveTo(p.X, p.Y);
            ++tickCount;

            if (autoColor && visible && tickCount % 6 == 0) CheckBackground(true);   // ~10 times a second
            if (fadeStep >= 0)
            {
                fadeStep++;
                ink = Lerp(fadeFrom, lightBackground ? inkOnLight : inkOnDark, fadeStep / (double)FadeSteps);
                Repaint();
                if (fadeStep >= FadeSteps) fadeStep = -1;
            }

            if (tickCount % 60 == 0 && visible)
            {
                Rectangle now = MonitorRect(monitor);   // resolution or layout changed?
                if (now != screen) SelectMonitor(lastX == int.MinValue ? now.Left : lastX, lastY == int.MinValue ? now.Top : lastY, true);
                uint f = Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOACTIVATE | Native.SWP_NOOWNERZORDER;
                Native.SetWindowPos(hLine.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
                Native.SetWindowPos(vLine.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
                Native.SetWindowPos(ruler.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
            }
        }

        private static void MoveTo(int x, int y)
        {
            if (!visible) return;
            SelectMonitor(x, y, false);
            x = Math.Max(screen.Left, Math.Min(screen.Right - 1, x));
            y = Math.Max(screen.Top, Math.Min(screen.Bottom - 1, y));
            if (x == lastX && y == lastY) return;
            bool xChanged = x != lastX, yChanged = y != lastY;
            lastX = x; lastY = y;
            int off = thickness / 2;

            // horizontal line: its fade depends on x, its position on y
            if (xChanged) { FillLine(hSurf, screen.Width, x - screen.Left, true); hSurf.Push(hLine.Handle, screen.Left, y - off); }
            else Native.SetWindowPos(hLine.Handle, IntPtr.Zero, screen.Left, y - off, 0, 0, SwpMove);

            // vertical line: its fade depends on y, its position on x
            if (yChanged) { FillLine(vSurf, screen.Height, y - screen.Top, false); vSurf.Push(vLine.Handle, x - off, screen.Top); }
            else Native.SetWindowPos(vLine.Handle, IntPtr.Zero, x - off, screen.Top, 0, 0, SwpMove);

            // ruler: redraw it only when it touches the edge of the monitor (so it doesn't spill onto the other one)
            int rx = x - rulerLen, ry = y - rulerLen, rs = 2 * rulerLen + 1;
            bool inside = screen.Contains(new Rectangle(rx, ry, rs, rs));
            if (!inside || rulerDirty) { FillRuler(rx, ry); rSurf.Push(ruler.Handle, rx, ry); rulerDirty = !inside; }
            else Native.SetWindowPos(ruler.Handle, IntPtr.Zero, rx, ry, 0, 0, SwpMove);
        }

        // Look at the screen around the mouse (diagonal spots, away from the crosshair's own lines)
        // and pick dark gray on a light background, light gray on a dark one.
        private static void CheckBackground(bool animate)
        {
            Native.POINT p;
            if (!Native.GetCursorPos(out p)) return;
            int ox = p.X - SampleRadius, oy = p.Y - SampleRadius, size = 2 * SampleRadius + 1;
            if (!sampler.CaptureScreen(ox, oy)) return;

            double sum = 0; int count = 0;
            int[] offs = { -48, -32, -16, 16, 32, 48 };
            foreach (int dy in offs)
                foreach (int dx in offs)
                {
                    int sx = p.X + dx, sy = p.Y + dy;
                    if (!screen.Contains(sx, sy)) continue;
                    int v = sampler.Pixels[(dy + SampleRadius) * size + (dx + SampleRadius)];
                    int r = (v >> 16) & 255, g = (v >> 8) & 255, b = v & 255;
                    sum += 0.299 * r + 0.587 * g + 0.114 * b;
                    count++;
                }
            if (count == 0) return;
            double lum = sum / count;

            // a little "dead zone" so it doesn't flicker on medium-gray backgrounds
            bool light = lightBackground ? lum > 105 : lum > 150;
            if (light == lightBackground) return;
            lightBackground = light;

            if (animate) { fadeFrom = ink; fadeStep = 0; }
            else ink = light ? inkOnLight : inkOnDark;
            if (cursorReplaced) ApplyCursor();
        }

        private static Color Lerp(Color a, Color b, double t)
        {
            t = Clamp01(t);
            return Color.FromArgb((int)Math.Round(a.R + (b.R - a.R) * t),
                                  (int)Math.Round(a.G + (b.G - a.G) * t),
                                  (int)Math.Round(a.B + (b.B - a.B) * t));
        }

        // Redraw everything at the current position (after a color change).
        private static void Repaint()
        {
            if (!visible || lastX == int.MinValue) return;
            int x = lastX, y = lastY, off = thickness / 2;
            FillLine(hSurf, screen.Width, x - screen.Left, true);
            hSurf.Push(hLine.Handle, screen.Left, y - off);
            FillLine(vSurf, screen.Height, y - screen.Top, false);
            vSurf.Push(vLine.Handle, x - off, screen.Top);
            int rx = x - rulerLen, ry = y - rulerLen;
            FillRuler(rx, ry);
            rSurf.Push(ruler.Handle, rx, ry);
        }

        // A 32x32 cursor that is just a see-through dot, hotspot in the middle.
        private static IntPtr MakeDotCursor(Color color)
        {
            const int size = 32;
            using (Bitmap bmp = new Bitmap(size, size, PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                using (SolidBrush b = new SolidBrush(Color.FromArgb((int)Math.Round(dotA * 255), color)))
                {
                    g.Clear(Color.Transparent);
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    float o = (size - dotSize) / 2f;
                    g.FillEllipse(b, o, o, dotSize, dotSize);
                }
                IntPtr hIcon = bmp.GetHicon();
                Native.ICONINFO info;
                Native.GetIconInfo(hIcon, out info);
                info.fIcon = false;
                info.xHotspot = size / 2;
                info.yHotspot = size / 2;
                IntPtr cur = Native.CreateIconIndirect(ref info);
                if (info.hbmColor != IntPtr.Zero) Native.DeleteObject(info.hbmColor);
                if (info.hbmMask != IntPtr.Zero) Native.DeleteObject(info.hbmMask);
                Native.DestroyIcon(hIcon);
                return cur;
            }
        }

        private static void ApplyCursor()
        {
            IntPtr dot = lightBackground ? dotOnLight : dotOnDark;
            if (!replaceCursor || dot == IntPtr.Zero) return;
            foreach (uint id in CursorIds)
                Native.SetSystemCursor(Native.CopyIcon(dot), id); // SetSystemCursor takes ownership of the copy
            cursorReplaced = true;
        }

        private static void RestoreCursor()
        {
            if (!cursorReplaced) return;
            Native.SystemParametersInfo(Native.SPI_SETCURSORS, 0, IntPtr.Zero, 0); // reload the user's normal cursors
            cursorReplaced = false;
        }

        private static void SetVisible(bool show)
        {
            visible = show;
            if (show)
            {
                hLine.Show(); vLine.Show(); ruler.Show();
                ApplySizes();
                ApplyCursor();
                OnTimer(null, EventArgs.Empty);
            }
            else
            {
                hLine.Hide(); vLine.Hide(); ruler.Hide();
                RestoreCursor();
            }
        }

        private static void BuildTray()
        {
            Bitmap bmp = new Bitmap(16, 16, PixelFormat.Format32bppArgb);
            using (Graphics g = Graphics.FromImage(bmp))
            using (SolidBrush b = new SolidBrush(Color.FromArgb(160, 160, 160)))
            {
                g.Clear(Color.Transparent);
                g.FillRectangle(b, 7, 0, 2, 16);
                g.FillRectangle(b, 0, 7, 16, 2);
                g.FillRectangle(b, 3, 5, 1, 6);
                g.FillRectangle(b, 12, 5, 1, 6);
                g.FillRectangle(b, 5, 3, 6, 1);
                g.FillRectangle(b, 5, 12, 6, 1);
            }

            ContextMenuStrip menu = new ContextMenuStrip();
            menu.RightToLeft = RightToLeft.Yes;
            menu.Items.Add("הסתר / הצג   (Ctrl+Alt+X)", null, delegate { SetVisible(!visible); });
            menu.Items.Add("יציאה", null, delegate { Application.Exit(); });

            tray = new NotifyIcon();
            tray.Icon = Icon.FromHandle(bmp.GetHicon());
            tray.Text = "כוונת אפורה - Ctrl+Alt+X להסתרה";
            tray.ContextMenuStrip = menu;
            tray.DoubleClick += delegate { SetVisible(!visible); };
            tray.Visible = true;
        }

        private static void Cleanup()
        {
            if (timer != null) timer.Stop();
            if (hook != IntPtr.Zero) { Native.UnhookWindowsHookEx(hook); hook = IntPtr.Zero; }
            if (ruler != null) Native.UnregisterHotKey(ruler.Handle, 1);
            RestoreCursor();
            if (tray != null) { tray.Visible = false; tray.Dispose(); tray = null; }
        }
    }
}
'@

try {
    Add-Type -TypeDefinition $code -ReferencedAssemblies System.Windows.Forms, System.Drawing -ErrorAction Stop
    [GrayCrosshair.App]::Run($AutoColor, $ColorOnDark, $ColorOnLight, $Color, $Thickness, $RulerLength, $TickStep, $DotSize,
        $CenterOpacity, $EdgeOpacity, $FadeCurve, $RulerOpacity, $DotOpacity, $ReplaceCursor)
}
catch {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show("Crosshair error:`n`n$($_.Exception.Message)", 'Gray Crosshair') | Out-Null
}

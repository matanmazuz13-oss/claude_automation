# =====================================================================
#  Gray full-screen crosshair cursor for Windows
#  כוונת אפורה לעכבר עם קווים שחוצים את כל המסך
#
#  הפעלה:  לחיצה כפולה על Start-Crosshair.bat
#  הסתרה/הצגה: Ctrl + Alt + X   |   יציאה: אייקון ליד השעון > יציאה
# =====================================================================

# ----------------------------- הגדרות --------------------------------
$Color         = '#808080'  # צבע הקווים, השנתות והנקודה (אפור חזק)
$Thickness     = 1          # עובי הקווים שחוצים את המסך (פיקסלים)
$RulerLength   = 80         # אורך הסרגל עם השנתות מכל צד של המרכז
$TickStep      = 6          # מרווח בין השנתות
$DotSize       = 6          # גודל הנקודה במרכז
$Opacity       = 1.0        # אטימות: 1.0 = מלא, 0.5 = חצי שקוף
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

        public const uint LWA_COLORKEY = 0x1;
        public const uint LWA_ALPHA = 0x2;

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

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X; public int Y; }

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
        public static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint crKey, byte bAlpha, uint dwFlags);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")]
        public static extern IntPtr BeginDeferWindowPos(int n);
        [DllImport("user32.dll")]
        public static extern IntPtr DeferWindowPos(IntPtr info, IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")]
        public static extern bool EndDeferWindowPos(IntPtr info);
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
        [DllImport("gdi32.dll")]
        public static extern bool DeleteObject(IntPtr h);
        [DllImport("user32.dll")]
        public static extern bool SystemParametersInfo(uint action, uint param, IntPtr pv, uint winIni);
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();
        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    }

    // A borderless, click-through, always-on-top window that never takes focus.
    public class OverlayWindow : Form
    {
        public static readonly Color KeyColor = Color.FromArgb(255, 0, 255);
        private readonly bool useColorKey;
        private readonly byte alpha;
        public event EventHandler HotkeyPressed;

        public OverlayWindow(bool useColorKey, byte alpha)
        {
            this.useColorKey = useColorKey;
            this.alpha = alpha;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            ControlBox = false;
            Text = string.Empty;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint, true);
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

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            uint flags = Native.LWA_ALPHA;
            if (useColorKey) flags |= Native.LWA_COLORKEY;
            Native.SetLayeredWindowAttributes(Handle, (uint)ColorTranslator.ToWin32(KeyColor), alpha, flags);
        }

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
        private static Rectangle screen;
        private static Color ink;
        private static int thickness, rulerLen, tickStep, dotSize;
        private static bool replaceCursor, visible = true, cursorReplaced;
        private static int lastX = int.MinValue, lastY = int.MinValue, tickCount;
        private static IntPtr hook = IntPtr.Zero, dotCursor = IntPtr.Zero;
        private static Native.LowLevelMouseProc hookProc;
        private static NotifyIcon tray;
        private static System.Windows.Forms.Timer timer;

        public static void Run(string colorHex, int thick, int rulerLength, int step, int dot, double opacity, bool replace)
        {
            bool isNew;
            using (Mutex mutex = new Mutex(true, "Local\\GrayFullScreenCrosshair", out isNew))
            {
                if (!isNew) return; // already running

                try { if (!Native.SetProcessDpiAwarenessContext(new IntPtr(-4))) Native.SetProcessDPIAware(); }
                catch { try { Native.SetProcessDPIAware(); } catch { } }

                ink = ColorTranslator.FromHtml(colorHex);
                if (ink.ToArgb() == OverlayWindow.KeyColor.ToArgb()) ink = Color.FromArgb(254, 0, 255);
                thickness = Math.Max(1, thick);
                tickStep = Math.Max(2, step);
                rulerLen = Math.Max(tickStep, rulerLength);
                dotSize = Math.Max(1, dot);
                replaceCursor = replace;
                byte a = (byte)Math.Max(26, Math.Min(255, (int)Math.Round(opacity * 255)));

                hLine = new OverlayWindow(false, a);
                vLine = new OverlayWindow(false, a);
                ruler = new OverlayWindow(true, a);
                hLine.BackColor = ink;
                vLine.BackColor = ink;
                ruler.BackColor = OverlayWindow.KeyColor;
                ruler.Paint += PaintRuler;
                ruler.HotkeyPressed += delegate { SetVisible(!visible); };

                screen = SystemInformation.VirtualScreen;
                int r = 2 * rulerLen + 1;
                hLine.Bounds = new Rectangle(screen.Left, screen.Top, screen.Width, thickness);
                vLine.Bounds = new Rectangle(screen.Left, screen.Top, thickness, screen.Height);
                ruler.Bounds = new Rectangle(screen.Left, screen.Top, r, r);
                hLine.Show(); vLine.Show(); ruler.Show();
                ApplySizes();

                // Ctrl + Alt + X toggles the crosshair
                Native.RegisterHotKey(ruler.Handle, 1, 0x1 | 0x2 | 0x4000, (uint)Keys.X);

                BuildTray();

                if (replaceCursor) dotCursor = MakeDotCursor();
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

        private static void ApplySizes()
        {
            int r = 2 * rulerLen + 1;
            Native.SetWindowPos(hLine.Handle, Native.HWND_TOPMOST, screen.Left, screen.Top, screen.Width, thickness, Native.SWP_NOACTIVATE);
            Native.SetWindowPos(vLine.Handle, Native.HWND_TOPMOST, screen.Left, screen.Top, thickness, screen.Height, Native.SWP_NOACTIVATE);
            Native.SetWindowPos(ruler.Handle, Native.HWND_TOPMOST, screen.Left, screen.Top, r, r, Native.SWP_NOACTIVATE);
            lastX = int.MinValue;
        }

        private static void PaintRuler(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(OverlayWindow.KeyColor);
            int c = rulerLen;
            int n = rulerLen / tickStep;
            using (SolidBrush b = new SolidBrush(ink))
            {
                for (int i = 1; i <= n; i++)
                {
                    int d = i * tickStep;
                    int half = (i % 5 == 0) ? 7 : 3;   // every 5th tick is longer
                    int len = 2 * half + 1;
                    // marks on the horizontal line
                    g.FillRectangle(b, c - d, c - half, 1, len);
                    g.FillRectangle(b, c + d, c - half, 1, len);
                    // marks on the vertical line
                    g.FillRectangle(b, c - half, c - d, len, 1);
                    g.FillRectangle(b, c - half, c + d, len, 1);
                }
            }
        }

        private static IntPtr HookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0 && wParam.ToInt32() == Native.WM_MOUSEMOVE)
            {
                Native.MSLLHOOKSTRUCT info = (Native.MSLLHOOKSTRUCT)Marshal.PtrToStructure(lParam, typeof(Native.MSLLHOOKSTRUCT));
                int x = Math.Max(screen.Left, Math.Min(screen.Right - 1, info.pt.X));
                int y = Math.Max(screen.Top, Math.Min(screen.Bottom - 1, info.pt.Y));
                MoveTo(x, y);
            }
            return Native.CallNextHookEx(hook, nCode, wParam, lParam);
        }

        private static void OnTimer(object sender, EventArgs e)
        {
            Native.POINT p;
            if (Native.GetCursorPos(out p)) MoveTo(p.X, p.Y);

            if (++tickCount % 60 == 0 && visible)
            {
                Rectangle now = SystemInformation.VirtualScreen;
                if (now != screen) { screen = now; ApplySizes(); }
                uint f = Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOACTIVATE | Native.SWP_NOOWNERZORDER;
                Native.SetWindowPos(hLine.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
                Native.SetWindowPos(vLine.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
                Native.SetWindowPos(ruler.Handle, Native.HWND_TOPMOST, 0, 0, 0, 0, f);
            }
        }

        private static void MoveTo(int x, int y)
        {
            if (!visible || (x == lastX && y == lastY)) return;
            lastX = x; lastY = y;
            int off = thickness / 2;
            int hx = screen.Left, hy = y - off;
            int vx = x - off, vy = screen.Top;
            int rx = x - rulerLen, ry = y - rulerLen;

            IntPtr dwp = Native.BeginDeferWindowPos(3);
            if (dwp != IntPtr.Zero) dwp = Native.DeferWindowPos(dwp, hLine.Handle, IntPtr.Zero, hx, hy, 0, 0, SwpMove);
            if (dwp != IntPtr.Zero) dwp = Native.DeferWindowPos(dwp, vLine.Handle, IntPtr.Zero, vx, vy, 0, 0, SwpMove);
            if (dwp != IntPtr.Zero) dwp = Native.DeferWindowPos(dwp, ruler.Handle, IntPtr.Zero, rx, ry, 0, 0, SwpMove);
            if (dwp != IntPtr.Zero && Native.EndDeferWindowPos(dwp)) return;

            Native.SetWindowPos(hLine.Handle, IntPtr.Zero, hx, hy, 0, 0, SwpMove);
            Native.SetWindowPos(vLine.Handle, IntPtr.Zero, vx, vy, 0, 0, SwpMove);
            Native.SetWindowPos(ruler.Handle, IntPtr.Zero, rx, ry, 0, 0, SwpMove);
        }

        // A 32x32 cursor that is just a gray dot, hotspot in the middle.
        private static IntPtr MakeDotCursor()
        {
            const int size = 32;
            using (Bitmap bmp = new Bitmap(size, size, PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                using (SolidBrush b = new SolidBrush(ink))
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
            if (!replaceCursor || dotCursor == IntPtr.Zero || cursorReplaced) return;
            foreach (uint id in CursorIds)
                Native.SetSystemCursor(Native.CopyIcon(dotCursor), id); // SetSystemCursor takes ownership of the copy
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
    [GrayCrosshair.App]::Run($Color, $Thickness, $RulerLength, $TickStep, $DotSize, $Opacity, $ReplaceCursor)
}
catch {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show("Crosshair error:`n`n$($_.Exception.Message)", 'Gray Crosshair') | Out-Null
}

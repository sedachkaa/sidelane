using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Sidelane Setup")]
[assembly: AssemblyDescription("Установщик Sidelane")]
[assembly: AssemblyProduct("Sidelane")]
[assembly: AssemblyVersion("1.1.0.0")]
[assembly: AssemblyFileVersion("1.1.0.0")]

namespace SidelaneSetup
{
    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            bool uninstall = false;
            bool silent = false;
            bool restart = false;
            bool noSteam = false;
            bool run = false;
            if (args != null)
            {
                foreach (string arg in args)
                {
                    if (arg == "--uninstall" || arg == "/uninstall") uninstall = true;
                    else if (arg == "--silent" || arg == "/S") silent = true;
                    else if (arg == "--restart") restart = true;
                    else if (arg == "--no-steam") noSteam = true;
                    else if (arg == "--run") run = true;
                }
            }
            if (silent)
            {
                SetupForm form = new SetupForm(uninstall);
                Environment.ExitCode = form.RunSilent(uninstall, restart, noSteam, run);
                return;
            }
            Application.Run(new SetupForm(uninstall));
        }
    }

    class SetupForm : Form
    {
        const string AppName = "Sidelane";
        const string Payload = "Sidelane.exe";
        const string LegacyName = "PortholeKSD";

        readonly bool uninstallMode;
        CheckBox steamCheck;
        CheckBox runCheck;
        CheckBox restartCheck;
        Button actionButton;
        Button closeButton;
        Label statusLabel;
        Label pathLabel;
        ProgressBar progress;
        bool finished;
        bool uninstallDone;

        static string InstallDir
        {
            get
            {
                return Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    AppName);
            }
        }

        public SetupForm(bool uninstall)
        {
            uninstallMode = uninstall;
            Text = uninstall ? "Удаление Sidelane" : "Установка Sidelane";
            ClientSize = new Size(560, 360);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Segoe UI", 9f);
            BackColor = Color.FromArgb(245, 247, 250);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
            catch { }

            Panel header = new Panel();
            header.Bounds = new Rectangle(0, 0, 560, 86);
            header.BackColor = Color.FromArgb(15, 23, 36);
            Controls.Add(header);

            Panel stripe = new Panel();
            stripe.Bounds = new Rectangle(0, 84, 560, 2);
            stripe.BackColor = Color.FromArgb(76, 130, 247);
            header.Controls.Add(stripe);

            Label title = new Label();
            title.Text = "Sidelane";
            title.ForeColor = Color.White;
            title.Font = new Font("Segoe UI", 20f, FontStyle.Bold);
            title.Bounds = new Rectangle(22, 12, 300, 40);
            header.Controls.Add(title);

            Label subtitle = new Label();
            subtitle.Text = "лобби и локальные порты для друзей через сеть Steam";
            subtitle.ForeColor = Color.FromArgb(150, 170, 190);
            subtitle.Bounds = new Rectangle(24, 53, 500, 20);
            header.Controls.Add(subtitle);

            Label what = new Label();
            what.Bounds = new Rectangle(24, 102, 512, 46);
            what.Text = uninstall
                ? "Удалить Sidelane, ярлыки и запись в Steam?"
                : "Установит приложение в папку пользователя, создаст ярлыки на рабочем столе и в меню «Пуск» и добавит в библиотеку Steam. Права администратора не нужны.";
            Controls.Add(what);

            pathLabel = new Label();
            pathLabel.Bounds = new Rectangle(24, 148, 512, 20);
            pathLabel.ForeColor = Color.FromArgb(90, 100, 115);
            pathLabel.Text = InstallDir;
            Controls.Add(pathLabel);

            steamCheck = new CheckBox();
            steamCheck.Text = "Добавить в библиотеку Steam";
            steamCheck.Checked = true;
            steamCheck.Bounds = new Rectangle(24, 182, 400, 22);
            Controls.Add(steamCheck);

            restartCheck = new CheckBox();
            restartCheck.Text = "Перезапустить Steam, если он открыт (ярлык появится сразу)";
            restartCheck.Checked = true;
            restartCheck.Bounds = new Rectangle(24, 206, 470, 22);
            Controls.Add(restartCheck);

            runCheck = new CheckBox();
            runCheck.Text = "Запустить Sidelane после установки";
            runCheck.Checked = true;
            runCheck.Bounds = new Rectangle(24, 230, 400, 22);
            Controls.Add(runCheck);

            progress = new ProgressBar();
            progress.Bounds = new Rectangle(24, 260, 512, 16);
            progress.Style = ProgressBarStyle.Continuous;
            Controls.Add(progress);

            statusLabel = new Label();
            statusLabel.Bounds = new Rectangle(24, 282, 512, 20);
            statusLabel.ForeColor = Color.FromArgb(90, 100, 115);
            statusLabel.Text = uninstall ? "Готово к удалению" : "Готово к установке";
            Controls.Add(statusLabel);

            actionButton = new Button();
            actionButton.Text = uninstall ? "Удалить" : "Установить";
            actionButton.Bounds = new Rectangle(350, 314, 102, 30);
            actionButton.Click += OnAction;
            Controls.Add(actionButton);

            closeButton = new Button();
            closeButton.Text = "Закрыть";
            closeButton.Bounds = new Rectangle(458, 314, 78, 30);
            closeButton.Click += delegate { Close(); };
            Controls.Add(closeButton);
            FormClosed += delegate
            {
                if (uninstallDone) ScheduleSelfDelete();
            };

            if (uninstall)
            {
                steamCheck.Visible = false;
                restartCheck.Visible = false;
                runCheck.Visible = false;
                progress.Visible = false;
                statusLabel.Top = 276;
            }
        }

        public int RunSilent(bool uninstall, bool restart, bool noSteam, bool run)
        {
            try
            {
                if (uninstall)
                {
                    DoUninstall();
                    ScheduleSelfDelete();
                }
                else
                {
                    steamCheck.Checked = !noSteam;
                    restartCheck.Checked = restart;
                    runCheck.Checked = run;
                    DoInstall();
                }
                Log("silent ok");
                return 0;
            }
            catch (Exception ex)
            {
                Log("silent failed: " + ex);
                return 1;
            }
        }

        static void Log(string text)
        {
            try
            {
                File.AppendAllText(Path.Combine(Path.GetTempPath(), "Sidelane-setup.log"),
                    DateTime.Now.ToString("s") + " " + text + Environment.NewLine);
            }
            catch { }
        }

        void OnAction(object sender, EventArgs e)
        {
            if (finished)
            {
                Close();
                return;
            }
            actionButton.Enabled = false;
            closeButton.Enabled = false;
            try
            {
                if (uninstallMode) DoUninstall();
                else DoInstall();
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, ex.Message, "Sidelane", MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                actionButton.Enabled = true;
                closeButton.Enabled = true;
                statusLabel.Text = "Ошибка — можно попробовать снова";
            }
        }

        void DoInstall()
        {
            StopApp();
            string exe = Path.Combine(InstallDir, AppName + ".exe");
            if (File.Exists(exe))
            {
                // После завершения старого процесса Windows может освобождать файл
                // ещё несколько сотен миллисекунд — ждём, а не падаем сразу.
                bool unlocked = false;
                for (int attempt = 0; attempt < 25; attempt++)
                {
                    try
                    {
                        using (FileStream probe = File.Open(exe, FileMode.Open, FileAccess.ReadWrite,
                                   FileShare.None)) { }
                        unlocked = true;
                        break;
                    }
                    catch (IOException)
                    {
                        System.Threading.Thread.Sleep(200);
                    }
                }
                if (!unlocked)
                {
                    throw new Exception("Sidelane уже запущен. Закройте его и повторите установку.");
                }
            }

            statusLabel.Text = "Создаю папку и распаковываю файлы…";
            Step(5);
            Directory.CreateDirectory(InstallDir);
            Extract(Payload, exe);
            File.WriteAllText(Path.Combine(InstallDir, "steam_appid.txt"), "480");
            Step(20);

            // Подчищаем следы прежнего имени (PortholeKSD), чтобы не оставалось двух ярлыков
            statusLabel.Text = "Убираю старые ярлыки…";
            CleanLegacy();
            Step(28);

            statusLabel.Text = "Создаю ярлыки…";
            CreateShortcuts(exe);
            WriteUninstallEntry(exe);
            CopySelf(Path.Combine(InstallDir, "uninstall.exe"));
            Step(55);

            int shortcutCode = 0;
            if (steamCheck.Checked)
            {
                statusLabel.Text = restartCheck.Checked
                    ? "Добавляю в Steam и перезапускаю его…"
                    : "Добавляю в библиотеку Steam…";
                Step(65);
                string args = (restartCheck.Checked ? "--restart-add-steam" : "--add-steam-shortcut")
                    + " --quiet";
                ProcessStartInfo psi = new ProcessStartInfo(exe, args);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = InstallDir;
                Process proc = Process.Start(psi);
                if (proc == null)
                {
                    shortcutCode = -1;
                }
                else if (!proc.WaitForExit(90000))
                {
                    try { proc.Kill(); } catch { }
                    shortcutCode = -1;
                }
                else
                {
                    shortcutCode = proc.ExitCode;
                }
                Log("steam shortcut exit code " + shortcutCode);
            }
            Step(100);

            finished = true;
            steamCheck.Enabled = false;
            restartCheck.Enabled = false;
            runCheck.Enabled = false;
            actionButton.Text = "Закрыть";
            actionButton.Enabled = true;
            closeButton.Enabled = true;
            statusLabel.Text = (steamCheck.Checked && shortcutCode != 0)
                ? "Установлено, но ярлык в Steam не добавлен — добавьте вручную или перезапустите установщик."
                : "Готово. Ярлык Sidelane — на рабочем столе.";

            if (runCheck.Checked)
            {
                try
                {
                    ProcessStartInfo run = new ProcessStartInfo(exe);
                    run.WorkingDirectory = InstallDir;
                    Process.Start(run);
                }
                catch { }
            }
        }

        void DoUninstall()
        {
            StopApp();
            statusLabel.Text = "Удаляю ярлыки…";
            Step(15);
            RemoveShortcuts();
            CleanLegacy();
            string exe = Path.Combine(InstallDir, AppName + ".exe");
            if (File.Exists(exe))
            {
                statusLabel.Text = "Убираю ярлык из Steam…";
                Step(45);
                try
                {
                    string args = (SteamRunning() ? "--restart-remove-steam" : "--remove-steam-shortcut")
                        + " --quiet";
                    ProcessStartInfo psi = new ProcessStartInfo(exe, args);
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.WorkingDirectory = InstallDir;
                    Process proc = Process.Start(psi);
                    if (proc != null && !proc.WaitForExit(60000))
                    {
                        try { proc.Kill(); } catch { }
                    }
                }
                catch { }
            }

            statusLabel.Text = "Удаляю запись из системы…";
            Step(75);
            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(
                    @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Sidelane", false);
            }
            catch { }
            Step(100);

            finished = true;
            uninstallDone = true;
            actionButton.Visible = false;
            actionButton.Enabled = false;
            closeButton.Enabled = true;
            closeButton.Text = "Закрыть";
            statusLabel.Text = "Удалено. Папка будет очищена после закрытия окна.";
        }

        static bool SteamRunning()
        {
            try
            {
                return Process.GetProcessesByName("steam").Length > 0;
            }
            catch
            {
                return false;
            }
        }

        static void StopApp()
        {
            foreach (string image in new string[] { AppName, LegacyName })
            {
                try
                {
                    foreach (Process proc in Process.GetProcessesByName(image))
                    {
                        try
                        {
                            proc.Kill();
                            proc.WaitForExit(5000);
                        }
                        catch { }
                    }
                }
                catch { }
            }
        }

        // Удаляет ярлыки, папку и запись удаления от старой версии PortholeKSD.
        static void CleanLegacy()
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            TryDelete(Path.Combine(desktop, LegacyName + ".lnk"));
            TryDelete(Path.Combine(programs, LegacyName + ".lnk"));
            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(
                    @"Software\Microsoft\Windows\CurrentVersion\Uninstall\" + LegacyName, false);
            }
            catch { }
            string oldDir = Path.Combine(local, LegacyName);
            try
            {
                if (Directory.Exists(oldDir)) Directory.Delete(oldDir, true);
            }
            catch { }
        }

        void Step(int value)
        {
            if (progress.Visible)
            {
                progress.Value = Math.Max(0, Math.Min(100, value));
            }
            Application.DoEvents();
        }

        void Extract(string resourceName, string target)
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            string temp = target + ".new";
            using (Stream stream = asm.GetManifestResourceStream(resourceName))
            {
                if (stream == null)
                {
                    throw new Exception("В установщике нет встроенного файла " + resourceName);
                }
                using (FileStream file = new FileStream(temp, FileMode.Create, FileAccess.Write))
                {
                    byte[] buffer = new byte[81920];
                    int read;
                    while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        file.Write(buffer, 0, read);
                    }
                }
            }
            // Сначала пишем во временный файл: при обрыве старый Sidelane.exe остаётся целым.
            try
            {
                if (File.Exists(target)) File.Delete(target);
                File.Move(temp, target);
            }
            catch
            {
                try { if (File.Exists(temp)) File.Delete(temp); } catch { }
                throw;
            }
        }

        void CopySelf(string target)
        {
            string self = Assembly.GetExecutingAssembly().Location;
            if (string.Equals(self, target, StringComparison.OrdinalIgnoreCase)) return;
            File.Copy(self, target, true);
        }

        void CreateShortcuts(string exe)
        {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            MakeShortcut(Path.Combine(desktop, AppName + ".lnk"), exe);
            MakeShortcut(Path.Combine(programs, AppName + ".lnk"), exe);
        }

        void RemoveShortcuts()
        {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            TryDelete(Path.Combine(desktop, AppName + ".lnk"));
            TryDelete(Path.Combine(programs, AppName + ".lnk"));
        }

        static void TryDelete(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); }
            catch { }
        }

        void MakeShortcut(string path, string exe)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return;
                object shell = Activator.CreateInstance(shellType);
                object shortcut = shellType.InvokeMember("CreateShortcut",
                    BindingFlags.InvokeMethod, null, shell, new object[] { path });
                Type type = shortcut.GetType();
                type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut,
                    new object[] { exe });
                type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut,
                    new object[] { InstallDir });
                type.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut,
                    new object[] { exe + ",0" });
                type.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut,
                    new object[] { "Sidelane — лобби и порты для друзей через Steam" });
                type.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            }
            catch { }
        }

        void WriteUninstallEntry(string exe)
        {
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(
                @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Sidelane"))
            {
                key.SetValue("DisplayName", "Sidelane");
                key.SetValue("DisplayVersion", "1.1.0");
                key.SetValue("Publisher", "Sidelane");
                key.SetValue("InstallLocation", InstallDir);
                key.SetValue("DisplayIcon", "\"" + exe + "\",0");
                key.SetValue("UninstallString",
                    "\"" + Path.Combine(InstallDir, "uninstall.exe") + "\" --uninstall");
                key.SetValue("QuietUninstallString",
                    "\"" + Path.Combine(InstallDir, "uninstall.exe") + "\" --uninstall --silent");
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        void ScheduleSelfDelete()
        {
            try
            {
                string self = Path.GetFullPath(Assembly.GetExecutingAssembly().Location);
                string dir = Path.GetFullPath(InstallDir);
                string prefix = dir.TrimEnd('\\') + "\\";
                // Удаляем сам установщик, только если он лежит в папке Sidelane
                // (запуск Setup.exe --uninstall из «Загрузок» не должен его съедать).
                string selfPart = self.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
                    ? "del /f /q \"" + self + "\" & "
                    : "";
                string command = "/c ping 127.0.0.1 -n 4 > nul & " + selfPart
                    + "rmdir /s /q \"" + dir + "\"";
                ProcessStartInfo psi = new ProcessStartInfo("cmd.exe", command);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process.Start(psi);
            }
            catch { }
        }
    }
}

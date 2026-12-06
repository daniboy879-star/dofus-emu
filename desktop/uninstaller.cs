using DofusFarm.Installation;
using System.Runtime.InteropServices;
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Dofus Touch Farm Uninstaller")]
[assembly: AssemblyDescription("Dofus Touch Virtualization Farm Native Uninstaller")]
[assembly: AssemblyCompany("Dofus Farm Project")]
[assembly: AssemblyProduct("Dofus Touch Farm")]
[assembly: AssemblyCopyright("Copyright © 2026")]
[assembly: AssemblyFileVersion("2.2.0.0")]
[assembly: AssemblyVersion("2.2.0.0")]

namespace DofusUninstall
{
    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            bool isQuiet = false;
            try
            {
                string baseDir = Path.TrimEndingDirectorySeparator(AppDomain.CurrentDomain.BaseDirectory);
                string exePath = Environment.ProcessPath ?? Application.ExecutablePath;
                string tempDir = Path.GetTempPath();

                bool noRespawn = false;
                int waitForPid = 0;
                string targetDir = baseDir;
                bool isForce = false;

                if (args != null)
                {
                    for (int i = 0; i < args.Length; i++)
                    {
                        if (args[i].Equals("-NoRespawn", StringComparison.OrdinalIgnoreCase) || args[i].Equals("/NoRespawn", StringComparison.OrdinalIgnoreCase))
                        {
                            noRespawn = true;
                        }
                        else if (args[i].Equals("-WaitForPid", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                        {
                            int.TryParse(args[i + 1], out waitForPid);
                        }
                        else if (args[i].Equals("-InstallDir", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                        {
                            targetDir = args[i + 1].Trim('"');
                        }
                        else if (args[i].Equals("/quiet", StringComparison.OrdinalIgnoreCase) || args[i].Equals("-quiet", StringComparison.OrdinalIgnoreCase))
                        {
                            isQuiet = true;
                        }
                        else if (args[i].Equals("/force", StringComparison.OrdinalIgnoreCase) || args[i].Equals("-force", StringComparison.OrdinalIgnoreCase))
                        {
                            isForce = true;
                        }
                    }
                }

                string registered = Registry.GetValue(@"HKEY_CURRENT_USER\Software\DofusFarm", "InstallPath", null) as string;
                if (!SamePath(registered, targetDir))
                    throw new IOException("This folder is not the registered Dofus Farm installation for this Windows account.");

                if (!noRespawn)
                {
                    int currentPid = Process.GetCurrentProcess().Id;
                    string tempExe = Path.Combine(tempDir, "dofus_uninstall_" + Guid.NewGuid().ToString("N") + ".exe");
                    try
                    {
                        File.Copy(exePath, tempExe, false);
                        var psiRestart = new ProcessStartInfo { FileName = tempExe, UseShellExecute = false };
                        psiRestart.ArgumentList.Add("-WaitForPid");
                        psiRestart.ArgumentList.Add(currentPid.ToString());
                        psiRestart.ArgumentList.Add("-InstallDir");
                        psiRestart.ArgumentList.Add(targetDir);
                        psiRestart.ArgumentList.Add("-NoRespawn");
                        if (isQuiet) psiRestart.ArgumentList.Add("/quiet");
                        if (isForce) psiRestart.ArgumentList.Add("/force");
                        Process.Start(psiRestart);
                        return;
                    }
                    catch (Exception ex) { Debug.WriteLine("[WARN] uninstaller: " + ex.Message); }
                }

                if (waitForPid > 0)
                {
                    try
                    {
                        using (Process parent = Process.GetProcessById(waitForPid))
                        {
                            parent.WaitForExit(10000);
                        }
                    }
                    catch (Exception ex) { Debug.WriteLine("[WARN] uninstaller: " + ex.Message); }
                    Thread.Sleep(400);
                    // Delay after waiting for the parent process to exit, giving the OS time to release resources.
                }

                if (isQuiet || isForce)
                {
                    RunUninstallSteps(targetDir, null);
                }
                else
                {
                    Application.Run(new UninstallForm(targetDir));
                }
            }
            catch (Exception ex)
            {
                Environment.ExitCode = 1;
                if (isQuiet) Console.Error.WriteLine(ex.Message);
                else MessageBox.Show("Uninstallation Error: " + ex.Message, "Dofus Touch Farm Uninstall", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally
            {
                string executable = Environment.ProcessPath;
                if (!string.IsNullOrEmpty(executable) && SamePath(Path.GetDirectoryName(executable), Path.GetTempPath()))
                {
                    string name = Path.GetFileNameWithoutExtension(executable);
                    if (name.StartsWith("dofus_uninstall_", StringComparison.OrdinalIgnoreCase) &&
                        Guid.TryParseExact(name.Substring("dofus_uninstall_".Length), "N", out _))
                        RetireTemporaryCopy(executable);
                }
            }
        }

        static bool SamePath(string left, string right)
        {
            return !string.IsNullOrWhiteSpace(left) && !string.IsNullOrWhiteSpace(right) &&
                string.Equals(Path.TrimEndingDirectorySeparator(Path.GetFullPath(left)),
                              Path.TrimEndingDirectorySeparator(Path.GetFullPath(right)), StringComparison.OrdinalIgnoreCase);
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool MoveFileEx(string existing, string replacement, int flags);

        static void RetireTemporaryCopy(string path)
        {
            try
            {
                string system = Environment.GetFolderPath(Environment.SpecialFolder.System);
                var cleanup = new ProcessStartInfo(Path.Combine(system, @"WindowsPowerShell\v1.0\powershell.exe"))
                {
                    UseShellExecute = false,
                    CreateNoWindow = true
                };
                cleanup.ArgumentList.Add("-NoProfile");
                cleanup.ArgumentList.Add("-NonInteractive");
                cleanup.ArgumentList.Add("-Command");
                cleanup.ArgumentList.Add("try { [Diagnostics.Process]::GetProcessById([int]$env:DF_UNINSTALL_PID).WaitForExit() } catch { Write-Debug $_.Exception.Message }; [IO.File]::Delete($env:DF_UNINSTALL_TEMP)");
                cleanup.Environment["DF_UNINSTALL_PID"] = Environment.ProcessId.ToString();
                cleanup.Environment["DF_UNINSTALL_TEMP"] = path;
                using var process = Process.Start(cleanup);
            }
            catch (System.ComponentModel.Win32Exception) { MoveFileEx(path, null, 4); }
        }

        public static void RunUninstallSteps(string targetDir, Action<int, string> onProgress)
        {
            using var operation = new Mutex(false, @"Global\DofusFarmSetup_SingleInstance_Mutex_2026");
            try
            {
                if (!operation.WaitOne(0)) throw new IOException("Another Dofus Farm install or removal is in progress.");
            }
            catch (AbandonedMutexException ex) { Debug.WriteLine("[WARN] Recovered the setup lock: " + ex.Message); }
            try
            {
                const string product = @"HKEY_CURRENT_USER\Software\DofusFarm";
                if (!SamePath(Registry.GetValue(product, "InstallPath", null) as string, targetDir))
                    throw new IOException("The registered application folder has changed. Reopen the uninstaller.");

                onProgress?.Invoke(20, "Checking the installed files and preserving your local data…");
                InstallFiles.RequireClosed(targetDir);
                bool managed = InstallFiles.Remove(targetDir);

                onProgress?.Invoke(75, "Removing this installation’s Windows registration…");
                string app = Path.Combine(targetDir, "DofusFarm.exe");
                string link = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Dofus Farm Manager.lnk");
                if (File.Exists(link))
                {
                    try
                    {
                        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                        dynamic shortcut = shell.CreateShortcut(link);
                        if (SamePath((string)shortcut.TargetPath, app)) File.Delete(link);
                    }
                    catch (Exception ex) { Debug.WriteLine("[WARN] shortcut: " + ex.Message); }
                }
                const string uninstall = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DofusTouchFarm";
                if (SamePath(Registry.GetValue(@"HKEY_CURRENT_USER\" + uninstall, "InstallLocation", null) as string, targetDir))
                    Registry.CurrentUser.DeleteSubKeyTree(uninstall, false);
                using (var settings = Registry.CurrentUser.OpenSubKey(@"Software\DofusFarm", true))
                    settings?.DeleteValue("InstallPath", false);

                const string protocol = @"Software\Classes\dofustouch";
                string command = Registry.GetValue(@"HKEY_CURRENT_USER\" + protocol + @"\shell\open\command", "", null) as string;
                if (InstallFiles.IsProtocolCommandFor(command, app))
                    Registry.CurrentUser.DeleteSubKeyTree(protocol, false);

                foreach (string key in new[] { "DOFUS_FARM_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT" })
                {
                    string owned = key == "DOFUS_FARM_HOME" ? targetDir : Path.Combine(targetDir, "sdk");
                    if (SamePath(Environment.GetEnvironmentVariable(key, EnvironmentVariableTarget.User), owned))
                        Environment.SetEnvironmentVariable(key, null, EnvironmentVariableTarget.User);
                }

                onProgress?.Invoke(100, managed ? "Application removed. Your local files are preserved." :
                    "Legacy installation unregistered. Its files are preserved.");
            }
            finally { operation.ReleaseMutex(); }
        }
    }

    public class UninstallForm : Form
    {
        private readonly string _targetDir;

        private Label _lblStatus;
        private SmoothProgressBar _progBar;
        private Button _btnUninstall;
        private Button _btnCancel;
        private bool _isRunning = false;

        public UninstallForm(string targetDir)
        {
            _targetDir = targetDir;

            this.Text = "Dofus Touch Farm — Uninstall";
            this.Size = new Size(500, 250);
            this.StartPosition = FormStartPosition.CenterScreen;
            this.FormBorderStyle = FormBorderStyle.FixedDialog;
            this.MaximizeBox = false;
            this.MinimizeBox = false;
            this.BackColor = Color.FromArgb(18, 19, 24);
            this.ForeColor = Color.White;
            this.Font = new Font("Segoe UI", 9.5f);

            Panel header = new Panel
            {
                Dock = DockStyle.Top,
                Height = 60,
                BackColor = Color.FromArgb(24, 26, 34)
            };
            Label title = new Label
            {
                Text = "UNINSTALL DOFUS TOUCH FARM",
                Font = new Font("Segoe UI", 11.5f, FontStyle.Bold),
                ForeColor = Color.White,
                AutoSize = true,
                Location = new Point(22, 18)
            };
            header.Controls.Add(title);

            _lblStatus = new Label
            {
                Text = "Remove the registered application? Your local profiles, learning data and personal files will be kept.",
                Location = new Point(22, 80),
                Size = new Size(440, 38),
                ForeColor = Color.FromArgb(203, 213, 225)
            };

            _progBar = new SmoothProgressBar(16, Color.FromArgb(220, 38, 38), Color.FromArgb(239, 68, 68))
            {
                Location = new Point(22, 122),
                Size = new Size(440, 16),
                Value = 0
            };

            _btnUninstall = new Button
            {
                Text = "Uninstall",
                Location = new Point(242, 158),
                Size = new Size(120, 36),
                BackColor = Color.FromArgb(185, 28, 28),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold),
                Cursor = Cursors.Hand
            };
            _btnUninstall.FlatAppearance.BorderSize = 0;
            _btnUninstall.Click += OnUninstallClick;

            _btnCancel = new Button
            {
                Text = "Cancel",
                Location = new Point(372, 158),
                Size = new Size(90, 36),
                BackColor = Color.FromArgb(40, 43, 56),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Cursor = Cursors.Hand
            };
            _btnCancel.FlatAppearance.BorderSize = 0;
            _btnCancel.Click += delegate { if (!_isRunning) this.Close(); };

            this.Controls.Add(header);
            this.Controls.Add(_lblStatus);
            this.Controls.Add(_progBar);
            this.Controls.Add(_btnUninstall);
            this.Controls.Add(_btnCancel);
        }

        private void OnUninstallClick(object sender, EventArgs e)
        {
            if (_isRunning) return;
            _isRunning = true;
            _btnUninstall.Enabled = false;
            _btnCancel.Enabled = false;
            _btnUninstall.Text = "Removing...";

            ThreadPool.QueueUserWorkItem(delegate
            {
                string completion = "Application removal finished.";
                try
                {
                    Program.RunUninstallSteps(_targetDir, delegate (int pct, string msg)
                    {
                        if (pct == 100) completion = msg;
                        if (this.IsDisposed || !this.IsHandleCreated) return;
                        try
                        {
                            this.BeginInvoke(new Action(delegate
                            {
                                _progBar.Value = pct;
                                _lblStatus.Text = msg;
                            }));
                        }
                        catch (Exception ex) { Debug.WriteLine("[WARN] uninstaller: " + ex.Message); }
                    });

                }
                catch (Exception ex)
                {
                    completion = "Removal stopped: " + ex.Message;
                    Environment.ExitCode = 1;
                }

                Thread.Sleep(500);
                // Brief UI delay so the status message is visible before proceeding.
                if (!this.IsDisposed && this.IsHandleCreated)
                {
                    try
                    {
                        this.Invoke(new Action(delegate
                        {
                            MessageBox.Show(completion, "Dofus Touch Farm", MessageBoxButtons.OK, MessageBoxIcon.Information);
                            this.Close();
                        }));
                    }
                    catch (Exception ex) { Debug.WriteLine("[WARN] uninstaller: " + ex.Message); }
                }
            });
        }
    }
}



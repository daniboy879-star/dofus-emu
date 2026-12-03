using System;
using System.Diagnostics;
using System.Text.RegularExpressions;

using System.Drawing;
using System.Drawing.Drawing2D;

using System.IO;

using System.Threading;

using System.Windows.Forms;
using DofusFarm.Hardware;

namespace DofusStandaloneSetup
{
    public class InstallerForm : Form

    {

        private InstallerEngine _engine;

        private string _stageDir;

        private string _targetDir;



        private Panel _headerPanel;

        private Label _titleLabel;

        private Label _subtitleLabel;

        private Label _lblTimer;



        private Panel _hwBannerPanel;

        private Label _lblSpecs;



        private Label _lblInstances;

        private ComboBox _cmbInstances;

        private Label _lblResTitle;

        private Label _lblResBadge;



        private Label _lblTarget;

        private TextBox _txtTarget;

        private Button _btnBrowse;



        private SmoothProgressBar _progBar;

        private Label _lblStatus;

        private Label _lblPctBadge;



        private Button _btnInstall;

        private Button _btnCancel;



        private System.Windows.Forms.Timer _uiTimer;

        private Stopwatch _installStopwatch;



        public InstallerForm(string stageDir, string defaultTarget)

        {

            _stageDir = stageDir;

            _targetDir = defaultTarget;

            _engine = new InstallerEngine(_stageDir, _targetDir);

            _installStopwatch = new Stopwatch();



            InitializeComponent();

            DetectHostHardwareAsync();

        }



        private void InitializeComponent()

        {

            this.Text = "Dofus Touch Farm — Setup";

            this.Size = new Size(640, 435);

            this.StartPosition = FormStartPosition.CenterScreen;

            this.FormBorderStyle = FormBorderStyle.FixedDialog;

            this.MaximizeBox = false;

            this.BackColor = Color.FromArgb(18, 19, 24);

            this.ForeColor = Color.FromArgb(235, 235, 240);

            this.Font = new Font("Segoe UI", 9.5f);

            this.DoubleBuffered = true;



            try

            {

                string exeLoc = Environment.ProcessPath;

                if (!string.IsNullOrEmpty(exeLoc) && File.Exists(exeLoc))

                    this.Icon = Icon.ExtractAssociatedIcon(exeLoc);

            }

            catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }



            _headerPanel = new Panel

            {

                Dock = DockStyle.Top,

                Height = 70,

                BackColor = Color.FromArgb(24, 26, 34),

                Padding = new Padding(22, 12, 22, 10)

            };



            _titleLabel = new Label

            {

                Text = "DOFUS TOUCH FARM",

                Font = new Font("Segoe UI", 13f, FontStyle.Bold),

                ForeColor = Color.White,

                AutoSize = true,

                Location = new Point(24, 12)

            };



            _subtitleLabel = new Label

            {

                Text = "Ultra-Fast Lightweight Standalone Multi-Account Client  •  Automatic Setup",

                Font = new Font("Segoe UI", 9f),

                ForeColor = Color.FromArgb(148, 163, 184),

                AutoSize = true,

                Location = new Point(25, 39)

            };



            _lblTimer = new Label

            {

                Text = "00:00",

                Font = new Font("Consolas", 10f, FontStyle.Bold),

                ForeColor = Color.FromArgb(52, 211, 153),

                AutoSize = true,

                Location = new Point(552, 16),

                Visible = false

            };



            _headerPanel.Controls.Add(_titleLabel);

            _headerPanel.Controls.Add(_subtitleLabel);

            _headerPanel.Controls.Add(_lblTimer);



            // Reassuring Hardware Verification Banner

            _hwBannerPanel = new Panel

            {

                Location = new Point(25, 84),

                Size = new Size(575, 34),

                BackColor = Color.FromArgb(22, 38, 36)

            };

            _lblSpecs = new Label

            {

                Text = "Checking PC hardware configuration...",

                Location = new Point(12, 7),

                Size = new Size(550, 20),

                ForeColor = Color.FromArgb(52, 211, 153),

                Font = new Font("Segoe UI", 9f, FontStyle.Bold)

            };

            _hwBannerPanel.Controls.Add(_lblSpecs);



            // Primary Allocation Controls (Instances, RAM, CPU Cores)

            _lblInstances = new Label { Text = "Accounts (Instances):", Location = new Point(25, 134), AutoSize = true, ForeColor = Color.FromArgb(203, 213, 225) };

            _cmbInstances = new ComboBox

            {

                DropDownStyle = ComboBoxStyle.DropDownList,

                BackColor = Color.FromArgb(28, 30, 40),

                ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat,

                Width = 240,

                Location = new Point(25, 157)

            };

            _cmbInstances.Items.AddRange(new object[] { "1 Instance", "2 Instances", "3 Instances", "4 Instances (Recommended)", "6 Instances", "8 Instances" });

            _cmbInstances.SelectedIndex = 3;



            _lblResTitle = new Label { Text = "Resource Architecture:", Location = new Point(290, 134), AutoSize = true, ForeColor = Color.FromArgb(203, 213, 225) };

            _lblResBadge = new Label

            {

                Text = "⚡ Dynamic Shared RAM & CPU Pool (Auto)",

                Location = new Point(290, 157),

                Size = new Size(310, 27),

                BackColor = Color.FromArgb(22, 38, 36),

                ForeColor = Color.FromArgb(52, 211, 153),

                Font = new Font("Segoe UI", 9f, FontStyle.Bold),

                TextAlign = ContentAlignment.MiddleCenter

            };



            // Installation Directory

            _lblTarget = new Label { Text = "Installation Folder:", Location = new Point(25, 200), AutoSize = true, ForeColor = Color.FromArgb(203, 213, 225) };

            _txtTarget = new TextBox

            {

                Text = _targetDir,

                Location = new Point(25, 223),

                Width = 472,

                BackColor = Color.FromArgb(26, 28, 36),

                ForeColor = Color.FromArgb(226, 232, 240),

                BorderStyle = BorderStyle.FixedSingle,

                Font = new Font("Segoe UI", 9.5f)

            };

            _btnBrowse = new Button

            {

                Text = "Change...",

                Location = new Point(505, 221),

                Size = new Size(95, 27),

                BackColor = Color.FromArgb(40, 43, 56),

                ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat,

                Cursor = Cursors.Hand

            };

            _btnBrowse.FlatAppearance.BorderSize = 0;

            _btnBrowse.Click += OnBrowseClick;



            // Progress Bar & Status

            bool isExisting = File.Exists(Path.Combine(_targetDir, "DofusFarm.exe"));

            if (isExisting)

            {

                _subtitleLabel.Text = "Existing installation detected  •  Updating in-place & preserving game data";

            }



            _lblStatus = new Label

            {

                Text = isExisting ? ("Ready to update existing installation at " + _targetDir) : "Ready to install. Optimal settings have been selected for your PC.",

                Location = new Point(25, 272),

                Size = new Size(500, 22),

                ForeColor = Color.FromArgb(203, 213, 225)

            };



            _lblPctBadge = new Label

            {

                Text = "0%",

                Location = new Point(530, 272),

                Size = new Size(70, 22),

                TextAlign = ContentAlignment.MiddleRight,

                ForeColor = Color.FromArgb(56, 189, 248),

                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)

            };



            _progBar = new SmoothProgressBar(18, Color.FromArgb(37, 99, 235), Color.FromArgb(16, 185, 129))
            {

                Location = new Point(25, 298),

                Size = new Size(575, 18),

                Value = 0

            };



            // Bottom Action Buttons

            _btnInstall = new Button

            {

                Text = isExisting ? "Update Now" : "Install Now",

                Location = new Point(345, 336),

                Size = new Size(155, 40),

                BackColor = Color.FromArgb(37, 99, 235),

                ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat,

                Font = new Font("Segoe UI", 10f, FontStyle.Bold),

                Cursor = Cursors.Hand

            };

            _btnInstall.FlatAppearance.BorderSize = 0;

            _btnInstall.MouseEnter += delegate { if (_btnInstall.Enabled) _btnInstall.BackColor = Color.FromArgb(59, 130, 246); };

            _btnInstall.MouseLeave += delegate { if (_btnInstall.Enabled) _btnInstall.BackColor = Color.FromArgb(37, 99, 235); };

            _btnInstall.Click += OnInstallClick;



            _btnCancel = new Button

            {

                Text = "Cancel",

                Location = new Point(510, 336),

                Size = new Size(90, 40),

                BackColor = Color.FromArgb(40, 43, 56),

                ForeColor = Color.FromArgb(203, 213, 225),

                FlatStyle = FlatStyle.Flat,

                Cursor = Cursors.Hand

            };

            _btnCancel.FlatAppearance.BorderSize = 0;

            _btnCancel.Click += delegate { this.Close(); };



            _uiTimer = new System.Windows.Forms.Timer { Interval = 500 };

            _uiTimer.Tick += delegate

            {

                if (_installStopwatch.IsRunning)

                {

                    TimeSpan ts = _installStopwatch.Elapsed;

                    _lblTimer.Text = string.Format("{0:D2}:{1:D2}", (int)ts.TotalMinutes, ts.Seconds);

                }

            };



            this.Controls.Add(_headerPanel);

            this.Controls.Add(_hwBannerPanel);

            this.Controls.Add(_lblInstances);

            this.Controls.Add(_cmbInstances);

            this.Controls.Add(_lblResTitle);

            this.Controls.Add(_lblResBadge);

            this.Controls.Add(_lblTarget);

            this.Controls.Add(_txtTarget);

            this.Controls.Add(_btnBrowse);

            this.Controls.Add(_lblStatus);

            this.Controls.Add(_lblPctBadge);

            this.Controls.Add(_progBar);

            this.Controls.Add(_btnInstall);

            this.Controls.Add(_btnCancel);



            _engine.OnProgress += delegate (int pct, string msg)

            {

                if (this.IsDisposed || !this.IsHandleCreated) return;

                try

                {

                    this.BeginInvoke(new Action(delegate

                    {

                        if (this.IsDisposed) return;

                        int clamped = Math.Min(100, Math.Max(0, pct));

                        _progBar.Value = clamped;

                        _lblPctBadge.Text = clamped + "%";

                        _lblStatus.Text = msg;

                    }));

                }

                catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }

            };

        }



        private void DetectHostHardwareAsync()

        {

            ThreadPool.QueueUserWorkItem(delegate

            {

                HardwareSpecs specs = HardwareSpecs.Detect();

                if (this.IsDisposed || !this.IsHandleCreated) return;

                try

                {

                    this.BeginInvoke(new Action(delegate

                    {

                        if (this.IsDisposed) return;

                        _lblSpecs.Text = string.Format("✓ PC Ready: {0}  •  {1} GB RAM ({2} Threads)",

                            specs.CpuName, specs.HostRamGB, specs.LogicalThreads);



                    }));

                }

                catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }

            });

        }



        private void OnBrowseClick(object sender, EventArgs e)

        {

            using (FolderBrowserDialog fbd = new FolderBrowserDialog())

            {

                fbd.SelectedPath = _txtTarget.Text;

                if (fbd.ShowDialog() == DialogResult.OK)

                {

                    _txtTarget.Text = fbd.SelectedPath;

                    bool exists = File.Exists(Path.Combine(_txtTarget.Text.Trim(), "DofusFarm.exe"));

                    _btnInstall.Text = exists ? "Update Now" : "Install Now";

                    _lblStatus.Text = exists ? ("Ready to update existing installation at " + _txtTarget.Text.Trim()) : "Ready to install.";

                }

            }

        }



        private bool _isInstalling = false;



        private void SetUiState(bool installing)

        {

            _isInstalling = installing;

            _btnInstall.Enabled = !installing;

            _btnCancel.Enabled = !installing;

            _btnBrowse.Enabled = !installing;

            _txtTarget.ReadOnly = installing;

            _cmbInstances.Enabled = !installing;



            if (installing)

            {

                _lblTimer.Visible = true;

                _installStopwatch.Restart();

                _uiTimer.Start();

                _btnInstall.Text = "Installing...";

                _btnInstall.BackColor = Color.FromArgb(51, 65, 85);

                this.Cursor = Cursors.WaitCursor;

            }

            else

            {

                _installStopwatch.Stop();

                _uiTimer.Stop();

                _btnInstall.Text = File.Exists(Path.Combine(_targetDir, "DofusFarm.exe")) ? "Update Now" : "Install Now";

                _btnInstall.BackColor = Color.FromArgb(37, 99, 235);

                this.Cursor = Cursors.Default;

            }

        }



        protected override void OnFormClosing(FormClosingEventArgs e)

        {

            if (_isInstalling && e.CloseReason == CloseReason.UserClosing)

            {

                DialogResult dr = MessageBox.Show(

                    "Setup is currently configuring your game instances.\nAre you sure you want to cancel?",

                    "Cancel Setup?",

                    MessageBoxButtons.YesNo,

                    MessageBoxIcon.Warning);

                if (dr == DialogResult.No)

                {

                    e.Cancel = true;

                    return;

                }

            }

            base.OnFormClosing(e);

        }



        private void OnInstallClick(object sender, EventArgs e)

        {

            if (_isInstalling) return;



            _targetDir = _txtTarget.Text.Trim();

            _engine.TargetDir = _targetDir;

            _engine.LaunchOnComplete = true;



            int instCount = 4;

            if (_cmbInstances.SelectedItem != null)

            {

                Match m = Regex.Match(_cmbInstances.SelectedItem.ToString(), @"(\d+)");

                if (m.Success) int.TryParse(m.Groups[1].Value, out instCount);

            }

            _engine.InstanceCount = instCount;

            _engine.RamMb = 0; // 0 = dynamic shared memory



            _engine.Cores = 0; // 0 = dynamic shared all cores



            SetUiState(true);



            _engine.RunInstall(

                delegate

                {

                    this.Invoke(new Action(delegate

                    {

                        SetUiState(false);

                        this.Close();

                    }));

                },

                delegate (Exception ex)

                {

                    this.Invoke(new Action(delegate

                    {

                        SetUiState(false);

                        MessageBox.Show("Installation Error: " + ex.Message, "Setup Error", MessageBoxButtons.OK, MessageBoxIcon.Error);

                    }));

                }

            );

        }

    }

}

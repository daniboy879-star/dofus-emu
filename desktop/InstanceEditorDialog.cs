using System;

using System.Collections.Concurrent;

using System.Collections.Generic;

using System.ComponentModel;

using System.Diagnostics;

using System.Drawing;
#if MAJORSILENCE_FORMS
using ContentAlignment = Majorsilence.Forms.ContentAlignment;
using Font = Majorsilence.Forms.Drawing.Font;
using Pen = Majorsilence.Forms.Drawing.Pen;
using SolidBrush = Majorsilence.Forms.Drawing.SolidBrush;
using Majorsilence.Forms.Drawing;
using Majorsilence.Forms.Drawing.Drawing2D;
#else
using ContentAlignment = System.Drawing.ContentAlignment;
using Font = System.Drawing.Font;
using Pen = System.Drawing.Pen;
using SolidBrush = System.Drawing.SolidBrush;
using System.Drawing.Drawing2D;
#endif

using System.IO;

using System.Linq;

using System.Runtime.CompilerServices;

using System.Runtime.InteropServices;

using System.Text;

using System.Text.RegularExpressions;

using System.Threading;

using System.Threading.Tasks;

#if MAJORSILENCE_FORMS
using Majorsilence.Forms;
#else
using System.Windows.Forms;
#endif

using DofusFarm.Engine;

using DofusFarm.Hardware;

using DofusFarm.Native;




namespace DofusFarm.UI
{
    public class InstanceEditorDialog : Form

    {

        private static readonly Random Rng = new Random();



        public string InstanceCustomName { get; private set; }

        public int SelectedRamMb { get; private set; }

        public int SelectedCores { get; private set; }

        public string SelectedProfileId { get; private set; }

        public string SelectedProxy { get; private set; }

        public bool DeleteRequested { get; private set; }



        private TextBox _txtCustomName;

        private ComboBox _cmbProfiles;

        private Button _btnRandomProfile;

        private TextBox _txtProxy;

        private Button _btnRandomProxy;

        private Button _btnSave;

        private Button _btnCancel;



        private readonly List<DeviceProfile> _profiles;



        public InstanceEditorDialog(bool isNew, string slotName, string currentCustomName, int currentRamMb, int currentCores, string currentProfileId, string currentProxy)

        {

            UiKit.ApplyDialogChrome(this,
                isNew ? ("Add New Instance (" + slotName + ")") : ("Edit Instance — " + currentCustomName + " (" + slotName + ")"),
                new Size(520, 385));



            _profiles = DeviceCatalog.GetAllProfiles();

            Color lblColor = Color.FromArgb(203, 213, 225), inputBg = Color.FromArgb(32, 34, 44);

            int y = 20;



            var lblName = new Label { Text = "Instance Name:", Location = new Point(22, y + 3), AutoSize = true, ForeColor = lblColor };

            _txtCustomName = new TextBox

            {

                Text = currentCustomName ?? slotName, Location = new Point(165, y), Width = 315,

                BackColor = inputBg, ForeColor = Color.White, BorderStyle = BorderStyle.FixedSingle, Font = new Font("Segoe UI", 10f, FontStyle.Bold)

            };

            y += 45;



            var lblRes = new Label { Text = "System Resources:", Location = new Point(22, y + 3), AutoSize = true, ForeColor = lblColor };

            var lblResVal = new Label

            {

                Text = "⚡ Shared Dynamic RAM & CPU Pool (Auto)",

                Location = new Point(165, y + 3),

                AutoSize = true,

                ForeColor = Color.FromArgb(52, 211, 153),

                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)

            };

            y += 45;



            var lblPhone = new Label { Text = "Device Profile:", Location = new Point(22, y + 3), AutoSize = true, ForeColor = lblColor };

            _cmbProfiles = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Location = new Point(165, y), Width = 235, BackColor = inputBg, ForeColor = Color.White, FlatStyle = FlatStyle.Flat };

            _cmbProfiles.Items.AddRange(_profiles.Select(p => (object)p.DisplayName).ToArray());

            int profIdx = _profiles.FindIndex(p => string.Equals(p.Id, currentProfileId, StringComparison.OrdinalIgnoreCase));

            if (_cmbProfiles.Items.Count > 0) _cmbProfiles.SelectedIndex = Math.Max(0, profIdx);



            _btnRandomProfile = MakeRandomButton(y);

            _btnRandomProfile.Click += delegate { if (_profiles.Count > 0) lock (Rng) _cmbProfiles.SelectedIndex = Rng.Next(_profiles.Count); };

            y += 45;



            var lblProxy = new Label { Text = "Proxy (Optional):", Location = new Point(22, y + 3), AutoSize = true, ForeColor = lblColor };

            _txtProxy = new TextBox

            {

                Text = MainForm.NormalizeProxyForComparison(currentProxy), Location = new Point(165, y), Width = 235,

                BackColor = inputBg, ForeColor = Color.White, BorderStyle = BorderStyle.FixedSingle, Font = new Font("Consolas", 9.5f)

            };

            _btnRandomProxy = MakeRandomButton(y);

            _btnRandomProxy.Click += delegate

            {

                string rnd = FarmEngine.GetRandomProxy();

                if (!string.IsNullOrEmpty(rnd)) _txtProxy.Text = rnd;

                else MessageBox.Show(this, "No proxies found in proxies.txt.\r\nAdd proxies (one per line) in proxies.txt first.", "Proxy Pool Empty", MessageBoxButtons.OK, MessageBoxIcon.Information);

            };

            var lblProxyHint = new Label

            {

                Text = "Format: IP:Port (leave blank to auto-assign from proxies.txt).",

                Location = new Point(165, y + 28), Size = new Size(320, 32), ForeColor = Color.FromArgb(148, 163, 184), Font = new Font("Segoe UI", 8.2f)

            };

            y += 75;



            _btnSave = new Button

            {

                Text = isNew ? "Create Instance" : "Save Changes", DialogResult = DialogResult.OK, Location = new Point(235, y),

                Size = new Size(145, 36), BackColor = Color.FromArgb(37, 99, 235), ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat, Font = new Font("Segoe UI", 9.5f, FontStyle.Bold), Cursor = Cursors.Hand

            };

            _btnSave.FlatAppearance.BorderSize = 0;

            _btnSave.Click += delegate

            {

                string cn = _txtCustomName.Text.Trim();

                InstanceCustomName = string.IsNullOrEmpty(cn) ? slotName : cn;

                SelectedRamMb = 0; // 0 = dynamic shared memory

                SelectedCores = 0; // 0 = dynamic shared all cores

                int pIdx = _cmbProfiles.SelectedIndex;

                SelectedProfileId = (pIdx >= 0 && pIdx < _profiles.Count) ? _profiles[pIdx].Id : "galaxy-tab-s6";

                SelectedProxy = _txtProxy.Text.Trim();

            };



            _btnCancel = new Button

            {

                Text = "Cancel", DialogResult = DialogResult.Cancel, Location = new Point(390, y),

                Size = new Size(90, 36), BackColor = Color.FromArgb(45, 48, 60), ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand

            };

            _btnCancel.FlatAppearance.BorderSize = 0;



            if (!isNew)

            {

                var btnDeleteInDlg = new Button

                {

                    Text = "Delete Instance", Location = new Point(22, y), Size = new Size(130, 36),

                    BackColor = Color.FromArgb(153, 27, 27), ForeColor = Color.White, FlatStyle = FlatStyle.Flat,

                    Font = new Font("Segoe UI", 9f, FontStyle.Bold), Cursor = Cursors.Hand

                };

                btnDeleteInDlg.FlatAppearance.BorderSize = 0;

                btnDeleteInDlg.Click += delegate { DeleteRequested = true; DialogResult = DialogResult.Abort; Close(); };

                Controls.Add(btnDeleteInDlg);

            }



            Controls.AddRange(new Control[]

            {

                lblName, _txtCustomName, lblRes, lblResVal,

                lblPhone, _cmbProfiles, _btnRandomProfile, lblProxy, _txtProxy, _btnRandomProxy, lblProxyHint, _btnSave, _btnCancel

            });

            AcceptButton = _btnSave;

            CancelButton = _btnCancel;

        }

        private static Button MakeRandomButton(int y)
        {
            var button = new Button
            {
                Text = "Random", Location = new Point(406, y - 1), Size = new Size(74, 26),
                BackColor = Color.FromArgb(79, 70, 229), ForeColor = Color.White, FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI", 8.5f, FontStyle.Bold), Cursor = Cursors.Hand
            };
            button.FlatAppearance.BorderSize = 0;
            return button;
        }

    }
}

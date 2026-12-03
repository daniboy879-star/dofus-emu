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
    public class CloneDialog : Form

    {

        public string TargetSlotName { get; private set; }

        public string TargetCustomName { get; private set; }

        public bool CloneState { get; private set; }



        private TextBox _txtCustomName;

        private CheckBox _chkState;

        private Button _btnOk;

        private Button _btnCancel;



        public CloneDialog(string sourceDisplayName, string targetSlotName, string suggestedCustomName)

        {

            TargetSlotName = targetSlotName;

            UiKit.ApplyDialogChrome(this, "Clone Instance — " + sourceDisplayName, new Size(440, 235));



            var lbl = new Label

            {

                Text = string.Format("Clone '{0}' into slot {1} with a unique hardware identity:", sourceDisplayName, targetSlotName),

                Location = new Point(20, 16), Size = new Size(390, 28), ForeColor = Color.FromArgb(203, 213, 225)

            };

            var lblName = new Label { Text = "New Instance Name:", Location = new Point(20, 56), AutoSize = true };

            _txtCustomName = new TextBox

            {

                Text = suggestedCustomName, Location = new Point(160, 53), Width = 240,

                BackColor = Color.FromArgb(32, 34, 44), ForeColor = Color.White, BorderStyle = BorderStyle.FixedSingle

            };

            _chkState = new CheckBox

            {

                Text = "Keep downloaded game files & map cache (Instant copy)", Checked = true,

                Location = new Point(20, 95), Size = new Size(390, 30), ForeColor = Color.FromArgb(52, 211, 153)

            };



            _btnOk = new Button

            {

                Text = "Clone Instance", DialogResult = DialogResult.OK, Location = new Point(195, 142),

                Size = new Size(115, 34), BackColor = Color.FromArgb(37, 99, 235), ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat, Font = new Font("Segoe UI", 9f, FontStyle.Bold), Cursor = Cursors.Hand

            };

            _btnOk.FlatAppearance.BorderSize = 0;

            _btnOk.Click += delegate

            {

                string cn = _txtCustomName.Text.Trim();

                TargetCustomName = string.IsNullOrEmpty(cn) ? targetSlotName : cn;

                CloneState = _chkState.Checked;

            };



            _btnCancel = new Button

            {

                Text = "Cancel", DialogResult = DialogResult.Cancel, Location = new Point(320, 142),

                Size = new Size(80, 34), BackColor = Color.FromArgb(45, 48, 60), ForeColor = Color.White,

                FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand

            };

            _btnCancel.FlatAppearance.BorderSize = 0;



            Controls.AddRange(new Control[] { lbl, lblName, _txtCustomName, _chkState, _btnOk, _btnCancel });

            AcceptButton = _btnOk;

            CancelButton = _btnCancel;

        }

    }




}

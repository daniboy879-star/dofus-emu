using System;
using System.Collections.Generic;
using System.Drawing;
#if MAJORSILENCE_FORMS
using Majorsilence.Forms;
using Majorsilence.Forms.Drawing;
#else
using System.Windows.Forms;
#endif

namespace DofusFarm.UI
{
    public sealed class ShortcutEditorForm : Form
    {
        private readonly Dictionary<string, int> _map;
        private readonly ListView _list;

        public ShortcutEditorForm(Dictionary<string, int> shortcuts)
        {
            _map = new Dictionary<string, int>(shortcuts, StringComparer.OrdinalIgnoreCase);
            Text = "AI shortcuts";
            Width = 520;
            Height = 300;
            StartPosition = FormStartPosition.CenterParent;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            BackColor = Color.FromArgb(20, 22, 28);
            ForeColor = Color.White;

            _list = new ListView();
            _list.View = View.Details;
            _list.FullRowSelect = true;
            _list.Columns.Add("Action", 330);
            _list.Columns.Add("Key", 120);
            _list.Location = new Point(14, 14);
            _list.Size = new Size(476, 190);
            _list.BackColor = Color.FromArgb(28, 30, 40);
            _list.ForeColor = Color.White;
            _list.KeyDown += OnKeyDown;
            Fill();

            var hint = new Label();
            hint.Text = "Select a row, then press the key you want.";
            hint.ForeColor = Color.FromArgb(148, 163, 184);
            hint.AutoSize = true;
            hint.Location = new Point(14, 210);
            Controls.Add(hint);

            var ok = new Button();
            ok.Text = "Save";
            ok.Location = new Point(320, 230);
            ok.Size = new Size(80, 28);
            ok.DialogResult = DialogResult.OK;
            Controls.Add(ok);

            var cancel = new Button();
            cancel.Text = "Cancel";
            cancel.Location = new Point(410, 230);
            cancel.Size = new Size(80, 28);
            cancel.DialogResult = DialogResult.Cancel;
            Controls.Add(cancel);

            AcceptButton = ok;
            CancelButton = cancel;
            Controls.Add(_list);
        }

        private void Fill()
        {
            AiSettings.FillShortcutList(_list, _map);
        }

        private void OnKeyDown(object sender, KeyEventArgs e)
        {
            if (_list.SelectedItems.Count == 0) return;
            if (AiSettings.BlockUnbindableKey(e)) return;
            string action = (string)_list.SelectedItems[0].Tag;
            _map[action] = (int)e.KeyData;
            Fill();
        }

        public Dictionary<string, int> Result
        {
            get { return _map; }
        }
    }
}

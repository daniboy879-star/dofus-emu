using System;
using System.Diagnostics;

namespace DofusFarm.UI
{
    public class SafeDataGridView : WF.DataGridView
    {
        public SafeDataGridView()
        {
#if MAJORSILENCE_FORMS
            ShowCellToolTips = false;
#endif
        }

#if MAJORSILENCE_FORMS
        protected override void OnMouseMove(WF.MouseEventArgs e)
        {
            try { base.OnMouseMove(e); }
            catch (ArgumentOutOfRangeException ex) { Debug.WriteLine("[WARN] SafeDataGridView OnMouseMove: " + ex.Message); }
        }
#endif
    }
}

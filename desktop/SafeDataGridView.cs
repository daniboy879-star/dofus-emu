using System;
using System.Diagnostics;
using System.Drawing;

namespace DofusFarm.UI
{
    /// <summary>
    /// DataGridView hardened against Majorsilence.Forms 26.11.20 crashes.
    /// On Linux/MAJORSILENCE_FORMS, OnMouseMove/GetToolTipText can throw
    /// ArgumentOutOfRangeException when tooltip/cell state is out of sync.
    /// </summary>
    public class SafeDataGridView : WF.DataGridView
    {
        public SafeDataGridView()
        {
#if MAJORSILENCE_FORMS
            // Bypasses GetToolTipText path in Majorsilence.Forms DataGridView.
            ShowCellToolTips = false;
#endif
        }

#if MAJORSILENCE_FORMS
        protected override void OnMouseMove(WF.MouseEventArgs e)
        {
            try
            {
                base.OnMouseMove(e);
            }
            catch (ArgumentOutOfRangeException ex)
            {
                // Majorsilence.Forms 26.11.20: GetToolTipText(Point) can index
                // an internal list out of range during mouse move. Swallow to keep
                // the grid alive; hover state may be stale for this one event.
                Debug.WriteLine("[WARN] SafeDataGridView OnMouseMove: " + ex.Message);
            }
        }
#endif
    }
}

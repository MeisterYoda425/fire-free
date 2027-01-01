package de.firefree.launcher;

import android.content.Context;
import android.graphics.Rect;
import android.widget.ScrollView;

/** A list for the remote: Android would jump to the focused row, here it glides there. */
class SoftScroll extends ScrollView {
    SoftScroll(Context c) { super(c); }

    @Override
    protected int computeScrollDeltaToGetChildRectOnScreen(Rect r) {
        int d = super.computeScrollDeltaToGetChildRectOnScreen(r);
        if (!isLaidOut()) return d;
        if (d != 0 || Glide.endY(this) != getScrollY()) glideTo(getScrollY() + d);
        return 0;
    }

    void glideTo(int y) {
        int end = getChildAt(0).getHeight() + getPaddingTop() + getPaddingBottom() - getHeight();
        Glide.y(this, Math.max(0, Math.min(y, end)));
    }
}

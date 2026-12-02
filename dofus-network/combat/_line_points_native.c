/*
 * Native port of combat.battle_solver.line_points.
 *
 * The pure-Python version is the reference: this must produce byte-identical
 * lists of (x, y) int tuples, including the client's Math.round semantics
 * (half toward +infinity, NOT Python's banker's rounding). The Python side
 * keeps its lru_cache and falls back to the reference implementation when this
 * module is absent or was built for another interpreter.
 *
 * Build with: python tools/build_native.py
 */

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>

/* Python's math.floor(value + 0.5) -- _js_round in battle_solver.py. */
static double js_round(double value)
{
    return floor(value + 0.5);
}

static PyObject *
line_points(PyObject *self, PyObject *args)
{
    int x1, y1, x2, y2;
    if (!PyArg_ParseTuple(args, "iiii", &x1, &y1, &x2, &y2)) {
        return NULL;
    }

    PyObject *out = PyList_New(0);
    if (out == NULL) {
        return NULL;
    }

    /* The client works in cell centres, hence the +0.5 on both ends. */
    double sx = (double)x1 + 0.5, sy = (double)y1 + 0.5;
    double cx = (double)x2 + 0.5, cy = (double)y2 + 0.5;

#define ADD_PAIR(a, b) do {                                                   \
        PyObject *pair = Py_BuildValue("(LL)", (long long)(a), (long long)(b)); \
        if (pair == NULL) {                                                    \
            Py_DECREF(out); return NULL;                                        \
        }                                                                       \
        if (PyList_Append(out, pair) != 0) {                                    \
            Py_DECREF(pair); Py_DECREF(out); return NULL;                        \
        }                                                                       \
        Py_DECREF(pair);                                                        \
    } while (0)

    /* Perfect diagonals are the client's fast path. */
    if (fabs(sx - cx) == fabs(sy - cy)) {
        long steps = (long)fabs(sx - cx);
        double dx = (cx > sx) ? 1.0 : -1.0;
        double dy = (cy > sy) ? 1.0 : -1.0;
        for (long i = 0; i < steps; i++) {
            ADD_PAIR(floor(sx + dx), floor(sy + dy));
            sx += dx;
            sy += dy;
        }
        return out;
    }

    int along_x = fabs(sx - cx) > fabs(sy - cy);
    double posx = sx, posy = sy;
    double stepx = 0.0, stepy = 0.0;
    long steps;
    if (along_x) {
        steps = (long)fabs(posx - cx);
        stepx = (cx >= posx) ? 1.0 : -1.0;
    } else {
        steps = (long)fabs(posy - cy);
        stepy = (cy >= posy) ? 1.0 : -1.0;
    }
    if (steps == 0) {
        return out;
    }

    double across_pos = along_x ? posy : posx;
    double across_end = along_x ? cy : cx;
    double across_step = (fabs(across_pos - across_end) / (double)steps)
                         * ((across_end > across_pos) ? 1.0 : -1.0);

    for (long i = 0; i < steps; i++) {
        double low = js_round(1e4 * across_pos + 5e3 * across_step) / 1e4;
        double high = js_round(1e4 * across_pos + 1.5e4 * across_step) / 1e4;

        double cells[2];
        int count;
        if (floor(low) == floor(high)) {
            cells[0] = floor(across_pos + across_step);
            count = 1;
            if (low == cells[0] && high < cells[0]) {
                cells[0] = ceil(across_pos + across_step);
            }
            if (high == cells[0] && low < cells[0]) {
                cells[0] = ceil(across_pos + across_step);
            }
        } else if (ceil(low) == ceil(high)) {
            cells[0] = ceil(across_pos + across_step);
            count = 1;
            if (low == cells[0] && high < cells[0]) {
                cells[0] = floor(across_pos + across_step);
            }
            if (high == cells[0] && low < cells[0]) {
                cells[0] = floor(across_pos + across_step);
            }
        } else {
            cells[0] = floor(low);
            cells[1] = floor(high);
            count = 2;
        }

        for (int j = 0; j < count; j++) {
            double value = cells[j];
            if (along_x) {
                ADD_PAIR(floor(posx + stepx), value);
            } else {
                ADD_PAIR(value, floor(posy + stepy));
            }
        }

        posx += stepx;
        posy += stepy;
        across_pos += across_step;
    }

#undef ADD_PAIR
    return out;
}

static PyMethodDef methods[] = {
    {"line_points", line_points, METH_VARARGS,
     "line_points(x1, y1, x2, y2) -> list of (x, y) tuples"},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module_def = {
    PyModuleDef_HEAD_INIT,
    "_line_points_native",
    "Native line_points for combat.battle_solver.",
    -1,
    methods,
    NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC
PyInit__line_points_native(void)
{
    return PyModule_Create(&module_def);
}

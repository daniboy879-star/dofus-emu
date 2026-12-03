/* Native Linux input compatibility for the unmodified client input module.
 *
 * The bundle selects touch-only listeners when `ontouchstart` exists, including
 * WebKit surfaces that also accept a mouse. Keep real touch events unchanged and
 * translate primary mouse gestures only on that surface. Mouse-only surfaces use
 * the bundle's normal mouse path. Windows supplies its own native touch emulation.
 */
(function () {
  'use strict';
  if (window.__DOFUS_INPUT_MODE !== 'native' || window.__DOFUS_LINUX_INPUT_INSTALLED) return;
  window.__DOFUS_LINUX_INPUT_INSTALLED = true;
  if (!('ontouchstart' in window)) return;

  var active = null;
  var nativeTouches = 0;
  var lastNativeTouch = null;
  var usePointer = typeof window.PointerEvent === 'function';
  var options = { capture: true, passive: false };

  function point(event, target) {
    var init = {
      identifier: 1, target: target,
      clientX: event.clientX, clientY: event.clientY,
      screenX: event.screenX || 0, screenY: event.screenY || 0,
      pageX: event.pageX == null ? event.clientX : event.pageX,
      pageY: event.pageY == null ? event.clientY : event.pageY
    };
    if (typeof window.Touch === 'function') {
      try { return new window.Touch(init); } catch (_) {}
    }
    return init;
  }

  function emit(type, source, ended) {
    var touch = point(source, active.target);
    var touches = ended ? [] : [touch];
    var init = { bubbles: true, cancelable: true, touches: touches,
      targetTouches: touches, changedTouches: [touch],
      altKey: !!source.altKey, ctrlKey: !!source.ctrlKey,
      metaKey: !!source.metaKey, shiftKey: !!source.shiftKey };
    var event;
    if (typeof window.TouchEvent === 'function') {
      try { event = new window.TouchEvent(type, init); } catch (_) {}
    }
    if (!event) {
      event = new window.Event(type, { bubbles: true, cancelable: true });
      ['touches', 'targetTouches', 'changedTouches', 'altKey', 'ctrlKey', 'metaKey', 'shiftKey'].forEach(function (key) {
        Object.defineProperty(event, key, { value: init[key] });
      });
    }
    // Internal marker distinguishes these events from genuine touch input. It
    // does not alter isTrusted or any browser security property.
    Object.defineProperty(event, '__dofusMouseTouch', { value: true });
    if (!active.target.dispatchEvent(event) && source.cancelable) source.preventDefault();
  }

  function cancel() {
    if (!active) return;
    emit('touchcancel', active.last, true);
    active = null;
  }

  function isMouse(event) {
    if (usePointer) return event.pointerType === 'mouse';
    if (event.sourceCapabilities && event.sourceCapabilities.firesTouchEvents) return false;
    // Older WebKit emits compatibility mouse events after a real touch without
    // sourceCapabilities. Suppress only the recent touch's nearby mouse stream.
    if (lastNativeTouch && Date.now() - lastNativeTouch.at < 800
        && Math.abs(event.clientX - lastNativeTouch.x) < 25
        && Math.abs(event.clientY - lastNativeTouch.y) < 25) return false;
    return true;
  }

  function start(event) {
    if (active || nativeTouches || !isMouse(event) || event.button !== 0 || event.isPrimary === false) return;
    if (!event.target || typeof event.target.dispatchEvent !== 'function') return;
    active = { target: event.target, pointerId: event.pointerId, last: event };
    emit('touchstart', event, false);
  }

  function move(event) {
    if (!active || !isMouse(event) || (usePointer && event.pointerId !== active.pointerId)) return;
    if (typeof event.buttons === 'number' && !(event.buttons & 1)) { cancel(); return; }
    active.last = event;
    emit('touchmove', event, false);
  }

  function end(event) {
    if (!active || !isMouse(event) || (usePointer && event.pointerId !== active.pointerId) || event.button !== 0) return;
    emit('touchend', event, true);
    active = null;
  }

  function onNativeTouch(event) {
    if (event.__dofusMouseTouch) return;
    nativeTouches = event.touches ? event.touches.length : 0;
    var changed = event.changedTouches && event.changedTouches[0];
    if (changed) lastNativeTouch = { at: Date.now(), x: changed.clientX, y: changed.clientY };
    if (nativeTouches) cancel();
  }

  ['touchstart', 'touchend', 'touchcancel'].forEach(function (type) {
    window.addEventListener(type, onNativeTouch, options);
  });
  window.addEventListener(usePointer ? 'pointerdown' : 'mousedown', start, options);
  window.addEventListener(usePointer ? 'pointermove' : 'mousemove', move, options);
  window.addEventListener(usePointer ? 'pointerup' : 'mouseup', end, options);
  if (usePointer) window.addEventListener('pointercancel', function (event) {
    if (active && event.pointerId === active.pointerId) cancel();
  }, options);
  window.addEventListener('blur', cancel, true);
})();

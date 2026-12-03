'use strict';

const vm = require('node:vm');

// Read a named data export from the shipped Webpack bundle without starting its
// application. The bootstrap is changed only in this in-memory test copy: the
// vendor file is never written and no entrypoint or game service is executed.
function dataExport(bundle, name) {
  if (!/^[A-Za-z_$][\w$]*$/.test(name)) throw new Error('Invalid export name');
  const bootstrap = /return ([A-Za-z_$][\w$]*)\.m=([A-Za-z_$][\w$]*),\1\.c=([A-Za-z_$][\w$]*),\1\.p="",\1\(0\)/g;
  if ([...bundle.matchAll(bootstrap)].length !== 1) {
    throw new Error('Expected one Webpack bootstrap; re-derive the data reader');
  }
  const scope = vm.createContext({});
  vm.runInContext(bundle.replace(bootstrap, 'return globalThis.__dataFactories=$2'), scope, { timeout: 5000 });
  if (!Array.isArray(scope.__dataFactories)) throw new Error('Webpack did not expose its module factories');
  const assignment = new RegExp('\\.' + name + '\\s*=');
  const factories = scope.__dataFactories.filter(factory => assignment.test(String(factory)));
  if (factories.length !== 1) throw new Error('Expected one ' + name + ' data factory, found ' + factories.length);

  // The tutorial module declares data and callbacks. Dependencies are inert:
  // enum constants remain numbers, while deferred helper calls stay callable.
  let dependency;
  dependency = new Proxy(function () { return dependency; }, {
    get(_target, property) {
      if (property === Symbol.toPrimitive) return () => 0;
      if (typeof property === 'string' && /^[A-Z][A-Z0-9_]*$/.test(property)) return 0;
      return dependency;
    }
  });
  const module = { exports: {} };
  scope.__dataFactory = factories[0];
  scope.__dataModule = module;
  scope.__inertRequire = () => dependency;
  // Keep module initialization bounded too: invoking a VM function directly
  // from this process would bypass the VM timeout on a changed data module.
  vm.runInContext('__dataFactory(__dataModule, __dataModule.exports, __inertRequire)',
    scope, { timeout: 5000 });
  if (!Object.prototype.hasOwnProperty.call(module.exports, name)) {
    throw new Error('Factory did not publish ' + name);
  }
  return module.exports[name];
}

module.exports = { dataExport };

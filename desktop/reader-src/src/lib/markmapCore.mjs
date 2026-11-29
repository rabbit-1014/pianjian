import {Transformer} from 'markmap-lib/no-plugins'
import {plugins} from 'markmap-lib/plugins'
// Official bundler plugins render code/math using imported implementations.
// Styles/fonts are provided by the Vite build and standalone export, locally.
for (const plugin of plugins) {
  if (plugin.config) Object.assign(plugin.config, {preloadScripts: [], scripts: [], styles: [], resources: []})
}
export const transformer = new Transformer(plugins)

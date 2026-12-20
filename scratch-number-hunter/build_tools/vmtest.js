const VM = require('scratch-vm'); const fs = require('fs');
const vm = new VM();
vm.loadProject(fs.readFileSync(process.argv[2])).then(async () => {
  const t = vm.runtime.targets;
  console.log('loaded targets:', t.map(x => x.getName() + '(' + x.sprite.costumes.length + ' costumes, ' + Object.keys(x.blocks._blocks).length + ' blocks)').join(', '));
  const out = await vm.saveProjectSb3();
  console.log('re-saved sb3 bytes:', out.size || out.byteLength);
  process.exit(0);
}).catch(e => { console.error('LOAD FAILED', e); process.exit(1); });

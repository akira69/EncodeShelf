const fs = require('node:fs');
const path = require('node:path');

const details = () => ({
  id: 'Tdarr_Plugin_encodeshelf_HEVC',
  Stage: 'Pre-processing',
  Name: 'EncodeShelf reviewed video conversion',
  Type: 'Video',
  Operation: 'Transcode',
  Description: 'Process a planned input from the dedicated EncodeShelf exchange.',
  Version: '1.2.0',
  Tags: 'pre-processing,ffmpeg,hevc,h264',
  Inputs: [],
});

function plugin(file, librarySettings, _inputs, otherArguments) {
  const result = {
    processFile: false, preset: '', container: '.mkv', handBrakeMode: false,
    FFmpegMode: false, reQueueAfter: false, infoLog: 'No eligible EncodeShelf manifest.',
  };
  const exchange = process.env.ENCODESHELF_EXCHANGE;
  const library = process.env.ENCODESHELF_LIBRARY_ID;
  if (!exchange || !library || librarySettings._id !== library ||
      path.dirname(file._id) !== path.join(exchange, 'input')) return result;
  const input = path.parse(file._id);
  const ids = /^([a-f0-9]{32})-([a-f0-9]{32})$/.exec(input.name);
  if (!ids) return result;
  try {
    const manifestPath = path.join(input.dir, input.name + '.json');
    const stat = fs.lstatSync(manifestPath);
    if (!stat.isFile() || stat.size > 16384) return result;
    const m = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    if (![1, 2, 3].includes(m.version) || m.library_id !== library || m.input !== input.base ||
        m.job_id.replace(/-/g, '') !== ids[1] || m.attempt !== ids[2] ||
        !['.mkv', '.mov', '.mp4', '.m4v'].includes(m.target_extension)) return result;
    const cache = path.parse(otherArguments.cacheFilePath);
    const output = path.join(cache.dir, cache.name + m.target_extension);
    result.container = m.target_extension;
    result.custom = {
      cliPath: process.env.ENCODESHELF_HELPER || '/opt/encodeshelf/ffmpeg-encodeshelf',
      args: [otherArguments.ffmpegPath, file._id, output], outputPath: output,
    };
    result.infoLog = 'EncodeShelf conversion · job ' + m.job_id + ' · attempt ' + m.attempt;
    result.processFile = true;
  } catch (error) {
    result.infoLog = 'Invalid EncodeShelf profile manifest: ' + error.message;
  }
  return result;
}

module.exports = {details, plugin};

module.exports = {
  content: ['./index.html', './offline.html', './portal.js'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Cairo', 'system-ui', 'sans-serif']
      },
      boxShadow: {
        '2xs': '0 1px 2px rgb(15 23 42 / 0.07)',
        xs: '0 1px 3px rgb(15 23 42 / 0.1)'
      }
    }
  }
};

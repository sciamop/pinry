module.exports = {
  devServer: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000/',
        changeOrigin: true,
        ws: true,
      },
      '/media': {
        target: 'http://127.0.0.1:8000/',
        changeOrigin: true,
      },
      '/static/js/': {
        target: 'http://127.0.0.1:8000/',
        changeOrigin: true,
      },
    },
  },
  pwa: {
    name: 'Pinry Mobile',
    appleMobileWebAppCapable: 'yes',
    appleMobileWebAppStatusBarStyle: 'black',
    // configure the workbox plugin
    workboxPluginMode: 'GenerateSW',
    // A new build takes over at once instead of waiting until every Pinry tab is closed
    // (with the defaults, a normal reload kept serving the old app from the cache).
    workboxOptions: {
      skipWaiting: true,
      clientsClaim: true,
    },
    iconPaths: {
      favicon32: 'favicon.png',
      favicon16: 'favicon.png',
      appleTouchIcon: 'favicon.png',
      // FIXME(winkidney): Add svg file for safari
      // maskIcon: 'img/icons/safari-pinned-tab.svg',
      msTileImage: 'favicon.png',
    },
  },
};

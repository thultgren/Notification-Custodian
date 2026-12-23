import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import Ai from './views/Ai.vue'
import History from './views/History.vue'
import Privacy from './views/Privacy.vue'
import Queue from './views/Queue.vue'
import Relays from './views/Relays.vue'
import Rules from './views/Rules.vue'
import Settings from './views/Settings.vue'
import './style.css'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: Queue, meta: { title: 'Alerts' } },
    { path: '/rules', component: Rules, meta: { title: 'Rules' } },
    { path: '/history', component: History, meta: { title: 'History' } },
    { path: '/ai', component: Ai, meta: { title: 'AI' } },
    { path: '/privacy', component: Privacy, meta: { title: 'Privacy' } },
    { path: '/relays', component: Relays, meta: { title: 'Relays' } },
    { path: '/settings', component: Settings, meta: { title: 'Settings' } },
    { path: '/:rest(.*)', redirect: '/' },
  ],
})
router.afterEach((to) => { document.title = `${to.meta.title} · Notification Custodian` })
createApp(App).use(router).mount('#app')

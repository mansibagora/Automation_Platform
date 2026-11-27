import axios from 'axios';

const DEFAULT_USER = import.meta.env.VITE_DEFAULT_USER || 'engineer_user';

const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '',
});

api.interceptors.request.use((config) => {
  const user = localStorage.getItem('portal_user') || DEFAULT_USER;
  config.headers['X-Portal-User'] = user;
  return config;
});

export default api;

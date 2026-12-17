import axios from 'axios';

const API_URL = `http://${window.location.hostname}:8000`;
export const TOKEN_STORAGE_KEY = 'auth_token';

const api = axios.create({
    baseURL: API_URL,
    headers: {
        'Content-Type': 'application/json',
    },
});

api.interceptors.request.use((config) => {
    const token = localStorage.getItem(TOKEN_STORAGE_KEY);
    if (token) {
        config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
});

export const getAuthToken = () => localStorage.getItem(TOKEN_STORAGE_KEY);

export const createUser = async (username, password) => {
    const response = await api.post('/users/', { username, password });
    return response.data;
};

export const loginUser = async (username, password) => {
    const response = await api.post('/login', { username, password });
    return response.data;
};

export const logoutUser = async () => {
    await api.post('/logout');
};

export const getWebSocketUrl = () => {
    const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const token = getAuthToken();
    return `${protocol}://${window.location.hostname}:8000/ws?access_token=${encodeURIComponent(token || '')}`;
};

export const getHistoryAggregated = async (startDate, aggregation = 'hour') => {
    const response = await api.get('/history/aggregated', {
        params: { start_date: startDate, aggregation },
    });
    return response.data;
};

export const getHistoryRaw = async (sensorId, startDate) => {
    const response = await api.get('/history/raw', {
        params: { sensor_id: sensorId, start_date: startDate },
    });
    return response.data;
};

export const acknowledgeAlarm = async (alarmId) => {
    const response = await api.post(`/acknowledge/${alarmId}`);
    return response.data;
};

export const getSystemStatus = async () => {
    const response = await api.get('/system/status');
    return response.data;
};

export default api;

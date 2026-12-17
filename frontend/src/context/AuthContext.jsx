import React, { createContext, useState, useContext } from 'react';
import { loginUser, logoutUser, TOKEN_STORAGE_KEY } from '../api';

const AuthContext = createContext(null);

const loadStoredUser = () => {
    try {
        const storedToken = localStorage.getItem(TOKEN_STORAGE_KEY);
        const storedUser = localStorage.getItem('user');
        return storedToken && storedUser ? JSON.parse(storedUser) : null;
    } catch {
        return null;
    }
};

export const AuthProvider = ({ children }) => {
    const [user, setUser] = useState(loadStoredUser);
    const loading = false;

    const login = async (username, password) => {
        try {
            const userData = await loginUser(username, password);
            const { access_token, ...userInfo } = userData;
            localStorage.setItem(TOKEN_STORAGE_KEY, access_token);
            localStorage.setItem('user', JSON.stringify(userInfo));
            setUser(userInfo);
            return { success: true };
        } catch (error) {
            return { success: false, error: error.response?.data?.detail || 'Login failed' };
        }
    };

    const logout = async () => {
        try {
            await logoutUser();
        } catch {
            // Token may already be expired; clear local state anyway.
        }
        setUser(null);
        localStorage.removeItem(TOKEN_STORAGE_KEY);
        localStorage.removeItem('user');
    };

    return (
        <AuthContext.Provider value={{ user, login, logout, loading }}>
            {!loading && children}
        </AuthContext.Provider>
    );
};

// eslint-disable-next-line react-refresh/only-export-components
export const useAuth = () => useContext(AuthContext);

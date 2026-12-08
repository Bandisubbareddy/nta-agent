import { createContext, useContext } from 'react';

// { user: {username, role}, logout: () => void }
export const AuthContext = createContext({ user: null, logout: () => {} });
export const useAuth = () => useContext(AuthContext);
export const ROLE_RANK = { viewer: 1, operator: 2, admin: 3 };
export const can = (user, role) => !!user && (ROLE_RANK[user.role] || 0) >= ROLE_RANK[role];

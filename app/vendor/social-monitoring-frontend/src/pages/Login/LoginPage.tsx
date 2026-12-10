import { useState } from "react";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { useLocation, useNavigate } from "react-router-dom";

import { keyframes } from "@emotion/react";

import {
    Alert,
    Box,
    IconButton,
    InputAdornment,
    Paper,
    TextField,
    Typography,
} from "@mui/material";

import { ThemeProvider } from "@mui/material/styles";

import LoadingButton from "@mui/lab/LoadingButton";

import HubRoundedIcon from "@mui/icons-material/HubRounded";
import EmailRoundedIcon from "@mui/icons-material/EmailRounded";
import LockRoundedIcon from "@mui/icons-material/LockRounded";
import VisibilityRoundedIcon from "@mui/icons-material/VisibilityRounded";
import VisibilityOffRoundedIcon from "@mui/icons-material/VisibilityOffRounded";

import darkTheme from "../../theme/darkTheme";

import { useAuth } from "../../context/AuthContext";

import {
    loginSchema,
    type LoginFormValues,
} from "../../validation/authSchema";

interface LocationState {

    from?: {
        pathname: string;
    };

}

const float = keyframes`
    0%, 100% { transform: translate(0, 0) scale(1); }
    50% { transform: translate(24px, -32px) scale(1.08); }
`;

const floatReverse = keyframes`
    0%, 100% { transform: translate(0, 0) scale(1); }
    50% { transform: translate(-28px, 26px) scale(1.06); }
`;

export default function LoginPage() {

    const { login } = useAuth();
    const navigate = useNavigate();
    const location = useLocation();

    const [error, setError] = useState<string | null>(null);
    const [submitting, setSubmitting] = useState(false);
    const [showPassword, setShowPassword] = useState(false);

    const {
        register,
        handleSubmit,
        formState: { errors },
    } = useForm<LoginFormValues>({

        resolver: zodResolver(loginSchema),

        defaultValues: {
            email: "",
            password: "",
        },

    });

    async function onSubmit(values: LoginFormValues) {

        setError(null);
        setSubmitting(true);

        try {

            await login(values.email, values.password);

            const state = location.state as LocationState | null;

            const redirectTo = state?.from?.pathname ?? "/social-analytics";

            navigate(redirectTo, { replace: true });

        }
        catch {

            setError("Invalid email or password.");

        }
        finally {

            setSubmitting(false);

        }

    }

    return (

        <ThemeProvider theme={darkTheme}>

            <Box
                sx={{
                    minHeight: "100vh",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    position: "relative",
                    overflow: "hidden",
                    p: 2,
                    background:
                        "radial-gradient(circle at 15% 15%, #1e293b 0%, #0b1120 55%), linear-gradient(160deg, #0b1120 0%, #0f172a 55%, #111827 100%)",
                }}
            >

                <Box
                    sx={{
                        position: "absolute",
                        top: "-12%",
                        left: "-10%",
                        width: 460,
                        height: 460,
                        borderRadius: "50%",
                        background:
                            "radial-gradient(circle, rgba(59,130,246,0.35), transparent 70%)",
                        filter: "blur(10px)",
                        animation: `${float} 14s ease-in-out infinite`,
                        pointerEvents: "none",
                    }}
                />

                <Box
                    sx={{
                        position: "absolute",
                        bottom: "-16%",
                        right: "-10%",
                        width: 520,
                        height: 520,
                        borderRadius: "50%",
                        background:
                            "radial-gradient(circle, rgba(99,102,241,0.30), transparent 70%)",
                        filter: "blur(10px)",
                        animation: `${floatReverse} 16s ease-in-out infinite`,
                        pointerEvents: "none",
                    }}
                />

                <Paper
                    elevation={0}
                    sx={{
                        position: "relative",
                        zIndex: 1,
                        width: 400,
                        p: 5,
                        borderRadius: 1.5,
                        bgcolor: "rgba(17,24,39,0.72)",
                        border: "1px solid rgba(148,163,184,0.15)",
                        backdropFilter: "blur(20px)",
                        boxShadow: "0 24px 70px rgba(0,0,0,0.5)",
                    }}
                >

                    <Box
                        sx={{
                            display: "flex",
                            flexDirection: "column",
                            alignItems: "center",
                            textAlign: "center",
                            mb: 3,
                        }}
                    >

                        <Box
                            sx={{
                                width: 56,
                                height: 56,
                                borderRadius: 1.25,
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "center",
                                mb: 2,
                                background: "linear-gradient(135deg, #3B82F6, #6366F1)",
                                boxShadow: "0 10px 28px rgba(59,130,246,0.45)",
                            }}
                        >

                            <HubRoundedIcon sx={{ color: "#fff", fontSize: 28 }} />

                        </Box>

                        <Typography
                            variant="h5"
                            sx={{ fontWeight: 700, color: "#F8FAFC" }}
                        >

                            Social Media Monitoring

                        </Typography>

                        <Typography
                            variant="body2"
                            sx={{ color: "#94A3B8", mt: 0.5 }}
                        >

                            Sign in to your pipeline health dashboard

                        </Typography>

                    </Box>

                    {error && (

                        <Alert
                            severity="error"
                            sx={{
                                mb: 2,
                                bgcolor: "rgba(239,68,68,0.12)",
                                color: "#FCA5A5",
                                border: "1px solid rgba(239,68,68,0.3)",
                            }}
                        >

                            {error}

                        </Alert>

                    )}

                    <Box
                        component="form"
                        onSubmit={handleSubmit(onSubmit)}
                        noValidate
                    >

                        <TextField
                            label="Email"
                            fullWidth
                            margin="normal"
                            autoFocus
                            {...register("email")}
                            error={!!errors.email}
                            helperText={errors.email?.message}
                            slotProps={{
                                input: {
                                    startAdornment: (
                                        <InputAdornment position="start">
                                            <EmailRoundedIcon
                                                fontSize="small"
                                                sx={{ color: "text.secondary" }}
                                            />
                                        </InputAdornment>
                                    ),
                                },
                            }}
                        />

                        <TextField
                            label="Password"
                            type={showPassword ? "text" : "password"}
                            fullWidth
                            margin="normal"
                            {...register("password")}
                            error={!!errors.password}
                            helperText={errors.password?.message}
                            slotProps={{
                                input: {
                                    startAdornment: (
                                        <InputAdornment position="start">
                                            <LockRoundedIcon
                                                fontSize="small"
                                                sx={{ color: "text.secondary" }}
                                            />
                                        </InputAdornment>
                                    ),
                                    endAdornment: (
                                        <InputAdornment position="end">
                                            <IconButton
                                                size="small"
                                                onClick={() => setShowPassword((prev) => !prev)}
                                                tabIndex={-1}
                                            >

                                                {showPassword

                                                    ? <VisibilityOffRoundedIcon fontSize="small" />

                                                    : <VisibilityRoundedIcon fontSize="small" />

                                                }

                                            </IconButton>

                                        </InputAdornment>
                                    ),
                                },
                            }}
                        />

                        <LoadingButton
                            type="submit"
                            variant="contained"
                            fullWidth
                            loading={submitting}
                            sx={{
                                mt: 3,
                                py: 1.2,
                                fontWeight: 700,
                                background: "linear-gradient(135deg, #3B82F6, #6366F1)",
                                boxShadow: "0 10px 28px rgba(59,130,246,0.35)",
                                "&:hover": {
                                    background: "linear-gradient(135deg, #2563EB, #4F46E5)",
                                },
                            }}
                        >

                            Log In

                        </LoadingButton>

                    </Box>

                </Paper>

            </Box>

        </ThemeProvider>

    );

}

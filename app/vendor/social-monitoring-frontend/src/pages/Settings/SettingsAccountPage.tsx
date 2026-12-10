import {
    Box,
    Paper,
    Stack,
    TextField,
    Typography,
} from "@mui/material";

import LoadingButton from "@mui/lab/LoadingButton";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { useAuth } from "../../context/AuthContext";
import { useSnackbar } from "../../hooks/useSnackbar";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    changePasswordSchema,
    type ChangePasswordFormValues,
} from "../../validation/authSchema";

export default function SettingsAccountPage() {

    const { user, changePassword } = useAuth();
    const snackbar = useSnackbar();

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors, isSubmitting },
    } = useForm<ChangePasswordFormValues>({

        resolver: zodResolver(changePasswordSchema),

        defaultValues: {
            currentPassword: "",
            newPassword: "",
            confirmPassword: "",
        },

    });

    async function onSubmit(values: ChangePasswordFormValues) {

        try {

            await changePassword(values.currentPassword, values.newPassword);

            snackbar.showSnackbar("Password changed successfully.");

            reset();

        }
        catch {

            snackbar.showSnackbar(
                "Unable to change password. Check your current password.",
                "error"
            );

        }

    }

    return (

        <Stack spacing={3}>

            <Paper
                sx={{
                    p: 3,
                    maxWidth: 480,
                }}
            >

                <Typography
                    variant="h6"
                    sx={{
                        fontWeight: 700,
                        mb: 0.5,
                    }}
                >

                    Account

                </Typography>

                <Typography
                    variant="body2"
                    color="text.secondary"
                    sx={{ mb: 3 }}
                >

                    Signed in as {user?.name} ({user?.email})

                </Typography>

                <Box
                    component="form"
                    onSubmit={handleSubmit(onSubmit)}
                    noValidate
                >

                    <TextField
                        label="Current Password"
                        type="password"
                        fullWidth
                        margin="normal"
                        {...register("currentPassword")}
                        error={!!errors.currentPassword}
                        helperText={errors.currentPassword?.message}
                    />

                    <TextField
                        label="New Password"
                        type="password"
                        fullWidth
                        margin="normal"
                        {...register("newPassword")}
                        error={!!errors.newPassword}
                        helperText={errors.newPassword?.message}
                    />

                    <TextField
                        label="Confirm New Password"
                        type="password"
                        fullWidth
                        margin="normal"
                        {...register("confirmPassword")}
                        error={!!errors.confirmPassword}
                        helperText={errors.confirmPassword?.message}
                    />

                    <LoadingButton
                        type="submit"
                        variant="contained"
                        loading={isSubmitting}
                        sx={{ mt: 2 }}
                    >

                        Change Password

                    </LoadingButton>

                </Box>

            </Paper>

            <AppSnackbar

                open={snackbar.open}

                message={snackbar.message}

                severity={snackbar.severity}

                onClose={() => snackbar.setOpen(false)}

            />

        </Stack>

    );

}

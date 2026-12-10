import { z } from "zod";

export const loginSchema = z.object({

    email: z.email("Enter a valid email address."),

    password: z.string().min(1, "Password is required."),

});

export type LoginFormValues = z.infer<typeof loginSchema>;

export const changePasswordSchema = z
    .object({

        currentPassword: z.string().min(1, "Current password is required."),

        newPassword: z.string().min(8, "New password must be at least 8 characters."),

        confirmPassword: z.string().min(1, "Please confirm your new password."),

    })
    .refine((data) => data.newPassword === data.confirmPassword, {

        message: "Passwords do not match.",

        path: ["confirmPassword"],

    });

export type ChangePasswordFormValues = z.infer<typeof changePasswordSchema>;

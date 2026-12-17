package com.sfp.boot;

import android.content.pm.ApplicationInfo;
import android.util.Log;

import java.io.File;

import dalvik.system.BaseDexClassLoader;
import dalvik.system.PathClassLoader;

/**
 * Builds the app's class loader as base.apk + the SFP client dex (API 28+).
 *
 * The client is not compiled into base.apk: it is either the copy bundled at
 * assets/sfp/client.dex or a newer build the client downloaded from the server
 * (see {@link SFPBootState}). Because the client is defined by the same loader as
 * the game, SFPPlaytimeStore keeps package-private access to com.ea.nimble.mtx.googleplay.
 *
 * Everything here must stay tiny and never throw: it runs before the Application exists.
 */
public class SFPComponentFactory extends androidx.core.app.CoreComponentFactory {
    static final String TAG = "SFPBoot";

    @Override
    public ClassLoader instantiateClassLoader(ClassLoader cl, ApplicationInfo aInfo) {
        ClassLoader base = super.instantiateClassLoader(cl, aInfo);
        try {
            File clientDex = SFPBootState.chooseClientDex(new File(aInfo.dataDir, "files/sfp"), aInfo.sourceDir);
            if (clientDex == null) {
                Log.e(TAG, "no SFP client dex; starting without it");
                return base;
            }
            StringBuilder path = new StringBuilder(aInfo.sourceDir);
            if (aInfo.splitSourceDirs != null) {
                for (String split : aInfo.splitSourceDirs) path.append(File.pathSeparatorChar).append(split);
            }
            path.append(File.pathSeparatorChar).append(clientDex.getAbsolutePath());
            Log.i(TAG, "client " + System.getProperty("sfp.client.source") + " " + System.getProperty("sfp.client.sha"));
            return new SFPClassLoader(path.toString(), nativeLibraryPath(aInfo), base);
        } catch (Throwable t) {
            Log.e(TAG, "class loader setup failed", t);
            return base;
        }
    }

    /**
     * The same native search path the platform gives the app's own loader: the extracted lib dir,
     * then base.apk!/lib/<abi> (extractNativeLibs=false). The linker namespace (and, on x86 devices,
     * the ARM translation) is set up per class loader from this path, so it has to be ours, not borrowed.
     */
    static String nativeLibraryPath(ApplicationInfo aInfo) {
        StringBuilder sb = new StringBuilder();
        String dir = aInfo.nativeLibraryDir;
        if (dir != null) {
            sb.append(dir);
            String isa = new File(dir).getName();
            String abi = "arm64".equals(isa) ? "arm64-v8a" : "arm".equals(isa) ? "armeabi-v7a" : isa;
            sb.append(File.pathSeparatorChar).append(aInfo.sourceDir).append("!/lib/").append(abi);
        }
        return sb.toString();
    }

    /** base.apk + client dex, with the app's native library path; unknown classes fall back to the system's loader. */
    static final class SFPClassLoader extends PathClassLoader {
        private final ClassLoader orig;

        SFPClassLoader(String dexPath, String librarySearchPath, ClassLoader orig) {
            super(dexPath, librarySearchPath, orig.getParent());
            this.orig = orig;
        }

        @Override
        public String findLibrary(String name) {
            String found = super.findLibrary(name);
            if (found == null && orig instanceof BaseDexClassLoader) {
                found = ((BaseDexClassLoader) orig).findLibrary(name);
            }
            return found;
        }

        @Override
        protected Class<?> findClass(String name) throws ClassNotFoundException {
            try {
                return super.findClass(name);
            } catch (ClassNotFoundException e) {
                return orig.loadClass(name); // shared libraries the platform attached to the original loader
            }
        }
    }
}
